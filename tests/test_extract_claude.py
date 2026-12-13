"""The real Claude adapter, checked without a key: schema limits, request construction and response
parsing against a stubbed HTTP transport (no network)."""
import json
import math

import anthropic
import httpx2
import pytest
from PIL import Image

from invoiceflow import config, extract, offline, pages

UNSUPPORTED = {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf", "minLength", "maxLength",
               "minItems", "maxItems", "uniqueItems", "pattern"}


def walk(node, path="$"):
    if isinstance(node, dict):
        yield path, node
        for k, v in node.items():
            yield from walk(v, f"{path}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from walk(v, f"{path}[{i}]")


def test_schema_respects_structured_output_limits():
    s = extract.SCHEMA
    for path, node in walk(s):
        if node.get("type") == "object":
            assert node.get("additionalProperties") is False, path
            assert set(node.get("required", [])) == set(node.get("properties", {})), path
        assert not (UNSUPPORTED & node.keys()), path
        if "$ref" in node:
            assert set(node) == {"$ref"}, f"$ref with siblings at {path}"
    defs = s["$defs"]
    for name, d in defs.items():  # no recursion: a definition never references itself
        assert f"#/$defs/{name}" not in json.dumps(d), name
    assert set(extract.FIELDS) <= set(s["properties"])


def make_client(handler) -> anthropic.Anthropic:
    return anthropic.Anthropic(api_key="test-key", max_retries=0,
                               http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler)))


def message(content, stop_reason="end_turn", **extra) -> dict:
    return {"id": "msg_test", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": content, "stop_reason": stop_reason, "stop_sequence": None,
            "usage": {"input_tokens": 1000, "output_tokens": 500, "cache_creation_input_tokens": 0,
                      "cache_read_input_tokens": 0}, **extra}


@pytest.fixture
def sample(dataset, tmp_path):
    path = dataset / "c001.pdf"
    return path, pages.load_document(path, "application/pdf", tmp_path / "p")


def good_json(sample_pages) -> str:
    return offline.extract(sample_pages).data.model_dump_json()  # a schema-valid body to send back


def test_request_construction_for_a_pdf(sample):
    path, pgs = sample
    seen = {}

    def handler(request: httpx2.Request):
        seen["url"], seen["headers"], seen["body"] = request.url, request.headers, json.loads(request.content)
        return httpx2.Response(200, json=message([{"type": "text", "text": good_json(pgs)}]))

    extract.ClaudeExtractor(make_client(handler)).extract(path, "application/pdf", pgs)
    body = seen["body"]
    assert seen["url"].path == "/v1/messages"
    assert "server-side-fallback-2026-07-01" in seen["headers"]["anthropic-beta"]
    assert body["model"] == config.CLAUDE_MODEL == "claude-opus-5-5"
    assert body["fallbacks"] == "default"
    assert body["output_config"]["effort"] == "medium"
    assert body["output_config"]["format"] == {"type": "json_schema", "schema": extract.SCHEMA}
    assert "thinking" not in body and "temperature" not in body and "tool_choice" not in body  # Opus 5.5 rules
    assert body["system"][0]["cache_control"] == {"type": "ephemeral"}  # fixed instructions first, cached
    content = body["messages"][0]["content"]
    assert [b["type"] for b in content] == ["document", "text"]  # document before the text
    assert content[0]["source"]["media_type"] == "application/pdf"
    assert "Invoice No: INV-0042" in content[1]["text"] and 'text_source="text_layer"' in content[1]["text"]
    assert body["messages"][-1]["role"] == "user"  # no assistant prefill


def test_request_for_a_scan_sends_upright_page_images(dataset, tmp_path):
    path = dataset / "d025.jpg"  # sideways photo
    pgs = pages.load_document(path, "image/jpeg", tmp_path / "p")
    content = extract.build_content(path, "image/jpeg", pgs)
    assert [b["type"] for b in content] == ["image", "text"]
    assert 'text_source="ocr"' in content[-1]["text"]
    assert pgs[0].rotation in (90, 270) and pgs[0].width < pgs[0].height


def test_fit_image_respects_vision_limits():
    out = extract.fit_image(Image.new("RGB", (1654, 2339), "white"))  # A4 at 200 DPI
    assert max(out.size) <= 2576 and math.ceil(out.width / 28) * math.ceil(out.height / 28) <= 4784
    small = Image.new("RGB", (800, 600))
    assert extract.fit_image(small) is small


def test_parses_a_valid_response_and_prices_it(sample):
    path, pgs = sample
    body = [{"type": "thinking", "thinking": "", "signature": "sig"}, {"type": "text", "text": good_json(pgs)}]
    client = make_client(lambda r: httpx2.Response(200, json=message(body)))
    res = extract.ClaudeExtractor(client).extract(path, "application/pdf", pgs)
    assert res.error is None and res.problem is None and res.mode == "claude"
    assert res.data.invoice_number.value == "INV-0042" and res.data.total.value == "1339.20"
    assert (res.input_tokens, res.output_tokens) == (1000, 500)
    assert res.cost_usd == pytest.approx(1000 * 4 / 1e6 + 500 * 20 / 1e6)


@pytest.mark.parametrize("stop_reason,content,expect", [
    ("refusal", [], "refusal"),
    ("max_tokens", [{"type": "text", "text": '{"document_type": "invoice", "lang'}], "truncated"),
    ("end_turn", [{"type": "text", "text": '{"document_type": "invoice"}'}], "did not match the schema"),
])
def test_untrustworthy_outputs_become_problems_not_data(sample, stop_reason, content, expect):
    path, pgs = sample
    extra = {"stop_details": {"type": "refusal", "category": "cyber", "explanation": "x"}} if stop_reason == "refusal" else {}
    client = make_client(lambda r: httpx2.Response(200, json=message(content, stop_reason, **extra)))
    res = extract.ClaudeExtractor(client).extract(path, "application/pdf", pgs)
    assert res.data is None and res.error is None and expect in res.problem


@pytest.mark.parametrize("status,expect", [(500, "API error 500"), (401, "authentication failed"),
                                           (400, "request rejected"), (429, "rate limited")])
def test_api_errors_become_failed_results(sample, status, expect):
    path, pgs = sample
    err = {"type": "error", "error": {"type": "api_error", "message": "boom"}}
    client = make_client(lambda r: httpx2.Response(status, json=err))
    res = extract.ClaudeExtractor(client).extract(path, "application/pdf", pgs)
    assert res.data is None and expect in res.error


def test_mode_selection(monkeypatch):
    monkeypatch.setattr(config, "EXTRACTION_MODE", "auto")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    assert config.extraction_mode() == "offline"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    assert config.extraction_mode() == "claude"
    monkeypatch.setattr(config, "EXTRACTION_MODE", "offline")
    assert config.extraction_mode() == "offline"
