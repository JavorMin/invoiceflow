"""OCR engine bake-off on the degraded synthetic scans (d001-d010).

Run once per engine, each in its own venv so install sizes are measured separately:
    bakeoff/.venv-rapidocr/Scripts/python bakeoff/run_bakeoff.py rapidocr
    bakeoff/.venv-easyocr/Scripts/python  bakeoff/run_bakeoff.py easyocr
    bakeoff/.venv-paddle/Scripts/python   bakeoff/run_bakeoff.py paddle
    python bakeoff/run_bakeoff.py summary          (any env; prints the table)

Truth comes from the generator: the clean PDF behind each scan gives every word and its box;
the box is mapped through the same DPI scale and rotation the degradation applied.
"""
import json
import math
import os
import re
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
CACHE = HERE / ".cache"
os.environ.setdefault("PADDLE_PDX_CACHE_HOME", str(CACHE / "paddlex"))  # keep model downloads in the project
os.environ.setdefault("HF_HOME", str(CACHE / "hf"))
os.environ.setdefault("MODELSCOPE_CACHE", str(CACHE / "modelscope"))
CASES = [f"d{n:03d}" for n in range(1, 11)]
MODEL_DIRS = {"rapidocr": [], "easyocr": ["easyocr"], "paddle": ["paddlex", "hf", "modelscope"]}  # rapidocr ships models in its wheel


def norm(w: str) -> str:
    return re.sub(r"[^0-9a-z]", "", w.casefold())


def load_image(cid):
    import pymupdf
    from PIL import Image
    t = json.loads((ROOT / "data/labelled" / f"{cid}.truth.json").read_text(encoding="utf-8"))
    path = ROOT / "data/labelled" / t["file"]
    if path.suffix == ".pdf":  # image-only PDF: render back at the scan DPI
        pix = pymupdf.open(path)[0].get_pixmap(dpi=t["degrade"]["dpi"])
        return Image.frombytes("RGB", (pix.width, pix.height), pix.samples), t
    return Image.open(path).convert("RGB"), t


def truth_words(cid, t, size):
    import pymupdf
    from generator.generate import degraded_source
    n = int(cid[1:])
    pdf = degraded_source(n)[4]
    k = t["degrade"]["dpi"] / 72
    a = math.radians(t["degrade"]["angle"])
    cx, cy = size[0] / 2, size[1] / 2
    out = []
    for x0, y0, x1, y1, w, *_ in pymupdf.open(stream=pdf, filetype="pdf")[0].get_text("words"):
        pts = []
        for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
            x, y = x * k - cx, y * k - cy  # PIL rotate(+angle) turns content counter-clockwise
            pts.append((cx + x * math.cos(a) + y * math.sin(a), cy - x * math.sin(a) + y * math.cos(a)))
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        out.append((w, (min(xs), min(ys), max(xs), max(ys))))
    return out


def split_line(text, quad, conf):
    """Line-level result -> word boxes, splitting the line box by character count."""
    xs, ys = [p[0] for p in quad], [p[1] for p in quad]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    words, pos, n = [], 0, max(len(text), 1)
    for m in re.finditer(r"\S+", text):
        a, b = m.start() / n, m.end() / n
        words.append((m.group(), (x0 + a * (x1 - x0), y0, x0 + b * (x1 - x0), y1), conf))
    return words


def make_engine(name):
    import numpy as np
    if name == "rapidocr":
        from rapidocr import RapidOCR
        eng = RapidOCR()

        def run(img):
            r = eng(img, return_word_box=True)
            out = []
            for line in r.word_results or ():
                for w, conf, quad in line:
                    xs, ys = [p[0] for p in quad], [p[1] for p in quad]
                    out.append((w, (min(xs), min(ys), max(xs), max(ys)), float(conf)))
            return out
        return run, "onnxruntime CPU"
    if name == "easyocr":
        import easyocr
        reader = easyocr.Reader(["en"], gpu=True, model_storage_directory=str(CACHE / "easyocr"), verbose=False)

        def run(img):
            out = []
            for quad, text, conf in reader.readtext(np.asarray(img)):
                out += split_line(text, quad, float(conf))
            return out
        return run, "torch CUDA (RTX 3080 Ti)"
    if name == "paddle":
        from paddleocr import PaddleOCR
        ocr = PaddleOCR(lang="en", use_doc_orientation_classify=False, use_doc_unwarping=False,
                        use_textline_orientation=False)

        def run(img):
            out = []
            for res in ocr.predict(np.asarray(img)[:, :, ::-1].copy()):  # paddle expects BGR
                for text, conf, quad in zip(res["rec_texts"], res["rec_scores"], res["rec_polys"]):
                    out += split_line(text, [tuple(p) for p in quad], float(conf))
            return out
        return run, "paddlepaddle CPU"
    raise SystemExit(f"unknown engine {name}")


def iou(a, b):
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union else 0.0


def score(ocr_words, truth, printed):
    tw = Counter(norm(w) for w, _ in truth if norm(w))
    ow = Counter(norm(w) for w, _, _ in ocr_words if norm(w))
    matched = sum((tw & ow).values())
    # box quality: words whose normalized text is unique on both sides
    tbox = {norm(w): b for w, b in truth if tw[norm(w)] == 1}
    obox = {norm(w): b for w, b, _ in ocr_words if ow[norm(w)] == 1}
    ious = [iou(tbox[k], obox[k]) for k in tbox.keys() & obox.keys()]
    flat = norm(" ".join(w for w, _, _ in ocr_words))
    keys = [v for v in printed.values() if v]
    key_hits = sum(1 for v in keys if norm(v) in flat)
    return {"truth_words": sum(tw.values()), "ocr_words": sum(ow.values()), "matched": matched,
            "key_values": len(keys), "key_hits": key_hits, "iou_sum": sum(ious), "iou_n": len(ious),
            "mean_conf": sum(c for *_, c in ocr_words) / max(len(ocr_words), 1)}


def dir_mb(p: Path) -> float:
    return round(sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) / 2**20)


def run_engine(name):
    t0 = time.perf_counter()
    run, device = make_engine(name)
    images = [load_image(c) for c in CASES]
    run(images[0][0])  # warm-up (model download / CUDA init) is not counted per page
    init_s = time.perf_counter() - t0
    tot, per_page = Counter(), []
    for cid, (img, t) in zip(CASES, images):
        s = time.perf_counter()
        words = run(img)
        per_page.append(time.perf_counter() - s)
        r = score(words, truth_words(cid, t, img.size), t["printed"])
        tot.update({k: v for k, v in r.items() if k != "mean_conf"})
        tot["conf_sum"] += r["mean_conf"]
    venv = Path(sys.prefix)
    res = {
        "engine": name, "device": device, "pages": len(CASES),
        "word_recall": round(tot["matched"] / tot["truth_words"], 4),
        "word_precision": round(tot["matched"] / max(tot["ocr_words"], 1), 4),
        "key_value_recall": round(tot["key_hits"] / tot["key_values"], 4),
        "mean_box_iou": round(tot["iou_sum"] / max(tot["iou_n"], 1), 4),
        "mean_confidence": round(tot["conf_sum"] / len(CASES), 4),
        "seconds_per_page": round(sum(per_page) / len(per_page), 3),
        "init_plus_first_page_s": round(init_s, 1),
        "venv_mb": dir_mb(venv),
        "model_cache_mb": sum(dir_mb(CACHE / d) for d in MODEL_DIRS[name] if (CACHE / d).exists()),
    }
    (HERE / f"results-{name}.json").write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(res, indent=2))


def summary():
    rows = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(HERE.glob("results-*.json"))]
    cols = ["engine", "device", "word_recall", "word_precision", "key_value_recall", "mean_box_iou",
            "mean_confidence", "seconds_per_page", "init_plus_first_page_s", "venv_mb"]
    print("| " + " | ".join(cols) + " |")
    print("|" + "---|" * len(cols))
    for r in rows:
        print("| " + " | ".join(str(r[c]) for c in cols) + " |")


if __name__ == "__main__":
    summary() if sys.argv[1] == "summary" else run_engine(sys.argv[1])
