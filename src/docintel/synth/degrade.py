"""Scanner and phone-camera degradations for synthetic pages.

The order follows the physical process: paper/lighting -> placement on the glass
(skew, orientation) -> optics (blur) -> sensor (noise) -> dust (speckles) ->
compression (JPEG, applied when the page is embedded).
"""

from __future__ import annotations

import cv2
import numpy as np
import pymupdf

from docintel.ingest.preprocess import rotate90, rotate_bound


def degrade(gray: np.ndarray, recipe: dict, rng: np.random.Generator) -> np.ndarray:
    img = gray.astype(np.float32)
    if recipe.get("low_contrast"):
        ink, paper = 125.0, 215.0  # grey text on grey paper
        img = ink + (img / 255.0) * (paper - ink)
    if strength := recipe.get("shadow"):
        h, w = img.shape
        x = np.linspace(0, 1, w, dtype=np.float32)[None, :]
        y = np.linspace(0, 1, h, dtype=np.float32)[:, None]
        falloff = np.clip(1.0 - (0.75 * x + 0.25 * y), 0, 1) ** 1.6
        img = img * (1.0 - strength * falloff)
    if angle := recipe.get("skew"):
        border = int(np.percentile(img, 90))
        img, _ = rotate_bound(np.clip(img, 0, 255).astype(np.uint8), float(angle), border=border)
        img = img.astype(np.float32)
    if deg := recipe.get("rotate"):
        img, _ = rotate90(img, int(deg))
    if sigma := recipe.get("blur"):
        img = cv2.GaussianBlur(img, (0, 0), float(sigma))
    if sigma := recipe.get("noise"):
        img = img + rng.normal(0, float(sigma), img.shape).astype(np.float32)
    if density := recipe.get("speckle"):
        mask = rng.random(img.shape) < float(density)
        img[mask] = rng.integers(0, 70, int(mask.sum())).astype(np.float32)
    return np.clip(img, 0, 255).astype(np.uint8)


def add_image_page(doc: pymupdf.Document, img: np.ndarray, dpi: int, jpeg_quality: int | None = None) -> None:
    """Append ``img`` as a full-bleed page whose size matches the scan resolution."""
    if jpeg_quality:
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, int(jpeg_quality)])
    else:
        ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise RuntimeError("image encoding failed")
    h, w = img.shape[:2]
    page = doc.new_page(width=w * 72.0 / dpi, height=h * 72.0 / dpi)
    page.insert_image(page.rect, stream=buf.tobytes())
