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


def phone_photo(gray: np.ndarray, recipe: dict, rng: np.random.Generator) -> bytes:
    """A ticket photographed by hand: curved paper on a desk, tilted camera, one warm lamp. Returns a JPEG.

    ``recipe``: tilt (degrees), curl (0-1), light (0-1, 1 is bright), blur (sigma), size (height in pixels).
    """
    h, w = gray.shape
    size = int(recipe.get("size", 2400))
    out_h, out_w = size, size * 3 // 4
    curl = float(recipe.get("curl", 0.5))

    # Thermal print: grey ink that fades in some bands, on paper that is never pure white.
    ink = gray.astype(np.float32) / 255.0
    bands = cv2.resize(rng.random((9, 1)).astype(np.float32), (w, h), interpolation=cv2.INTER_CUBIC)
    paper = 1.0 - (1.0 - ink) * (0.72 + 0.23 * np.clip(bands, 0, 1))

    # Creases: faint lines where the paper was folded.
    for _ in range(int(rng.integers(1, 4))):
        y = int(rng.integers(h // 10, h * 9 // 10))
        paper[y : y + 3] *= 0.93
    fibre = cv2.GaussianBlur(rng.normal(0, 1, (h, w)).astype(np.float32), (0, 0), 6)
    paper *= 1.0 + 0.10 * fibre

    # The paper curves like the roll it came from: rows bend, and the light changes across the bend.
    x = np.linspace(-1, 1, w, dtype=np.float32)[None, :]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    bend = curl * 0.022 * w * (x**2 + 0.35 * x)
    paper = cv2.remap(paper, xx, yy + bend, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0.97)
    paper *= 1.0 - 0.16 * curl * np.clip(x, 0, 1) ** 2

    # Place it on the desk with a tilted camera.
    height = 0.93 * out_h
    scale = min(height / h, 0.86 * out_w / w)
    corners = np.array([[-w, -h], [w, -h], [w, h], [-w, h]], np.float32) * scale / 2
    a = np.deg2rad(float(recipe.get("tilt", 0.0)))
    turn = np.array([[np.cos(a), -np.sin(a)], [np.sin(a), np.cos(a)]], np.float32)
    corners = corners @ turn.T
    corners *= 1.0 + rng.uniform(-0.022, 0.022, (4, 1)).astype(np.float32)  # perspective
    corners += np.array([out_w / 2, out_h / 2], np.float32) + rng.uniform(-0.015, 0.015, 2).astype(np.float32) * out_w
    source = np.array([[0, 0], [w, 0], [w, h], [0, h]], np.float32)
    m = cv2.getPerspectiveTransform(source, corners.astype(np.float32))
    small = max(1.0, 1 / scale)
    if small > 1.3:  # avoid aliasing when the ticket gets smaller
        paper = cv2.GaussianBlur(paper, (0, 0), 0.35 * small)
    sheet = cv2.warpPerspective(paper, m, (out_w, out_h), flags=cv2.INTER_LINEAR)
    mask = cv2.warpPerspective(np.ones((h, w), np.float32), m, (out_w, out_h))
    shadow = cv2.GaussianBlur(mask, (0, 0), out_w / 90)
    desk = float(rng.uniform(0.45, 0.85)) * (1.0 - 0.35 * shadow)
    scene = sheet * mask + desk * (1.0 - mask)

    # One lamp: bright on one side, dark on the other.
    gy, gx = np.mgrid[0:out_h, 0:out_w].astype(np.float32)
    angle = rng.uniform(0, 2 * np.pi)
    ramp = (np.cos(angle) * (gx / out_w - 0.5) + np.sin(angle) * (gy / out_h - 0.5)) + 0.5
    light = float(recipe.get("light", 0.7))
    scene = scene * (0.45 + 0.5 * light) * (1.0 - 0.45 * np.clip(ramp, 0, 1))

    scene = cv2.GaussianBlur(scene, (0, 0), float(recipe.get("blur", 1.0)) * out_h / 2400)
    warm = np.array([0.80, 0.94, 1.0], np.float32)  # blue, green, red
    bgr = scene[..., None] * warm * 235.0
    bgr += rng.normal(0, 2.0 + 3.0 * (1.0 - light), (out_h, out_w, 1)).astype(np.float32)
    ok, buf = cv2.imencode(".jpg", np.clip(bgr, 0, 255).astype(np.uint8), [cv2.IMWRITE_JPEG_QUALITY, 84])
    if not ok:
        raise RuntimeError("image encoding failed")
    return buf.tobytes()
