"""Pages -> PNG images + words with boxes and confidences (PDF text layer, or OCR for scans/photos).

Box coordinates are pixels of the stored page PNG, so the review screen can draw them directly.
"""
import io
import math
import statistics
import threading
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf
from PIL import Image, ImageOps

from invoiceflow import config

MIN_TEXT_LAYER_WORDS = 5  # fewer real words than this -> treat the page as a scan


@dataclass
class Page:
    page_no: int                    # 1-based
    image_path: str
    width: int
    height: int
    words: list[dict]               # {"t": text, "b": [x0, y0, x1, y1], "c": confidence, "a": baseline angle}
    source: str                     # "text_layer" | "ocr"
    ocr_engine: str | None = None
    mean_conf: float = 1.0
    rotation: int = 0               # degrees the page image was turned to make it upright
    lines: list[dict] = field(default_factory=list)  # {"text", "conf", "words": [word indices]}

    @property
    def text(self) -> str:
        return "\n".join(l["text"] for l in self.lines)


# ---------------------------------------------------------------- OCR (RapidOCR, chosen by the bake-off)
_ocr_engine = None
_ocr_lock = threading.Lock()  # ponytail: one OCR call at a time; onnxruntime already uses every core per call


def _engine():
    global _ocr_engine
    if _ocr_engine is None:
        from rapidocr import RapidOCR
        _ocr_engine = RapidOCR(params={"Global.log_level": "warning"})  # the constructor sets its logger level
    return _ocr_engine


def _ocr_words(img: Image.Image) -> list[dict]:
    with _ocr_lock:
        r = _engine()(img, return_word_box=True)
    words = []
    for line in r.word_results or ():
        for text, conf, quad in line:
            (x0, y0), (x1, y1) = quad[0], quad[1]  # top-left, top-right -> baseline angle
            xs, ys = [p[0] for p in quad], [p[1] for p in quad]
            words.append({"t": text, "b": [min(xs), min(ys), max(xs), max(ys)], "c": round(float(conf), 4),
                          "a": math.atan2(y1 - y0, x1 - x0)})
    return words


def _sideways(words: list[dict]) -> bool:
    long = [w for w in words if len(w["t"]) >= 3]
    tall = [w for w in long if (w["b"][3] - w["b"][1]) > 1.5 * (w["b"][2] - w["b"][0])]
    return len(long) < 5 or len(tall) > len(long) / 2


def ocr_image(img: Image.Image) -> tuple[Image.Image, list[dict], int]:
    """OCR with auto-rotate: if text runs vertically (or almost nothing is found), try 90 and 270 degrees."""
    words = _ocr_words(img)
    if not _sideways(words):
        return img, words, 0
    best = (img, words, 0)
    for angle in (90, 270):
        turned = img.rotate(angle, expand=True)
        w = _ocr_words(turned)
        if sum(x["c"] for x in w) > sum(x["c"] for x in best[1]):
            best = (turned, w, angle)
    return best


# ---------------------------------------------------------------- lines
def build_lines(words: list[dict]) -> list[dict]:
    """Group words into visual lines. Uses the median baseline angle to undo skew first, so a 2 degree
    tilt does not push a row's amount onto the next row."""
    if not words:
        return []
    angles = [w["a"] for w in words if (w["b"][2] - w["b"][0]) > 2 * (w["b"][3] - w["b"][1])]
    theta = statistics.median(angles) if angles else 0.0
    c, s = math.cos(theta), math.sin(theta)

    def straight(w):  # rotate the box centre by -theta
        x, y = (w["b"][0] + w["b"][2]) / 2, (w["b"][1] + w["b"][3]) / 2
        return x * c + y * s, y * c - x * s

    items = sorted(((*straight(w), i) for i, w in enumerate(words)), key=lambda t: t[1])
    heights = [words[i]["b"][3] - words[i]["b"][1] for *_, i in items]
    tol = 0.5 * statistics.median(heights)
    rows, current, anchor = [], [], None
    for x, y, i in items:
        if current and abs(y - anchor) > tol:
            rows.append(current)
            current = []
        if not current:
            anchor = y
        current.append((x, i))
    rows.append(current)
    lines = []
    for row in rows:
        idx = [i for _, i in sorted(row)]
        lines.append({"text": " ".join(words[i]["t"] for i in idx),
                      "conf": round(sum(words[i]["c"] for i in idx) / len(idx), 4), "words": idx})
    return lines


# ---------------------------------------------------------------- documents
def sniff_mime(data: bytes) -> str | None:
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return None


def count_pages(data: bytes, mime: str) -> int:
    """Open the upload from memory (raises on a corrupt file) and count its pages."""
    if mime == "application/pdf":
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            if doc.page_count == 0:
                raise ValueError("PDF has no pages")
            return doc.page_count
    with Image.open(io.BytesIO(data)) as im:
        im.verify()
    return 1


def load_document(path: Path, mime: str, out_dir: Path) -> list[Page]:
    out_dir.mkdir(parents=True, exist_ok=True)
    pages = []
    if mime == "application/pdf":
        with pymupdf.open(path) as doc:
            for n, pdf_page in enumerate(doc, start=1):
                pix = pdf_page.get_pixmap(dpi=config.RENDER_DPI)
                img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                k = config.RENDER_DPI / 72
                words = [{"t": w[4], "b": [w[0] * k, w[1] * k, w[2] * k, w[3] * k], "c": 1.0, "a": 0.0}
                         for w in pdf_page.get_text("words")]
                if len(words) >= MIN_TEXT_LAYER_WORDS:
                    pages.append(_page(n, img, words, "text_layer", out_dir))
                else:
                    pages.append(_ocr_page(n, img, out_dir))
    else:
        with Image.open(path) as im:
            img = ImageOps.exif_transpose(im).convert("RGB")  # phone photos carry their rotation in EXIF
        pages.append(_ocr_page(1, img, out_dir))
    return pages


def _ocr_page(n: int, img: Image.Image, out_dir: Path) -> Page:
    img, words, rotation = ocr_image(img)
    page = _page(n, img, words, "ocr", out_dir, engine=config.OCR_ENGINE, rotation=rotation)
    page.mean_conf = round(sum(w["c"] for w in words) / len(words), 4) if words else 0.0
    return page


def _page(n, img, words, source, out_dir, engine=None, rotation=0) -> Page:
    path = out_dir / f"page-{n}.png"
    img.save(path)
    for w in words:
        w["b"] = [round(v, 1) for v in w["b"]]
    page = Page(n, str(path), img.width, img.height, words, source, engine, rotation=rotation)
    page.lines = build_lines(words)
    return page
