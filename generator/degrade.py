"""Fake a scan or phone photo from a clean page render: rotate, blur, noise, shadow, JPEG."""
import io
import random

import numpy as np
from PIL import Image, ImageFilter


def degrade(img: Image.Image, rng: random.Random, *, angle=None, blur=None, noise=None,
            jpeg=None, shadow=None) -> tuple[Image.Image, dict]:
    """Returns the degraded RGB image and the exact parameters used (stored in the truth file)."""
    p = {
        "angle": round(rng.uniform(-1.8, 1.8), 2) if angle is None else angle,
        "blur": round(rng.uniform(0.3, 0.9), 2) if blur is None else blur,
        "noise": round(rng.uniform(3, 10), 1) if noise is None else noise,
        "jpeg": rng.randint(45, 80) if jpeg is None else jpeg,
        "shadow": round(rng.uniform(0.0, 0.25), 2) if shadow is None else shadow,
    }
    img = img.convert("RGB")
    if p["angle"]:
        # PIL rotates counter-clockwise around the centre for positive angles.
        img = img.rotate(p["angle"], resample=Image.BICUBIC, expand=p["angle"] in (90, -90, 270),
                         fillcolor=(255, 255, 255))
    if p["blur"]:
        img = img.filter(ImageFilter.GaussianBlur(p["blur"]))
    a = np.asarray(img).astype(np.float32)
    if p["shadow"]:
        # darker towards the right edge, like a page photographed under a lamp
        ramp = np.linspace(1.0, 1.0 - p["shadow"], a.shape[1], dtype=np.float32)
        a *= ramp[None, :, None]
    if p["noise"]:
        nrng = np.random.default_rng(rng.randint(0, 2**31))
        a += nrng.normal(0, p["noise"], a.shape).astype(np.float32)
    img = Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=p["jpeg"])
    return Image.open(io.BytesIO(buf.getvalue())).convert("RGB"), p
