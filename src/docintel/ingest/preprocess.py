"""OpenCV preprocessing for scanned pages.

Order of operations (each step is recorded in ``PageQuality.steps``):

1. grayscale
2. blur detection: variance of the Laplacian over content tiles (measured, never "fixed")
3. denoise: median filter for speckles, then non-local means (always, strength scaled
   by the measured noise sigma)
4. background normalization: divide by an estimate of the paper, which removes
   shadows, uneven lighting and grey paper, then stretch ink to black
5. orientation: 0/90/180/270 via Tesseract OSD, with an OCR-confidence vote as fallback
6. deskew: projection-profile search over +/- ``deskew_max_angle`` degrees
7. finishing: optional CLAHE, unsharp mask on blurry pages, optional binarization

Contrast cleanup is step 4: dividing by the estimated background and stretching the
0.5th percentile to black restores ink/paper contrast. Calibration on the synthetic
scans showed CLAHE on top of that amplifies paper texture into junk "words", so it
is opt-in (DOCINTEL_CLAHE=true), e.g. for camera photos with very uneven ink.

Every geometric step is an affine transform. They are composed into one 3x3 matrix
(original rendered pixels -> processed pixels), so OCR boxes can be mapped back to
the original page (``Preprocessed.to_original``).
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from docintel.config import Settings
from docintel.models import PageQuality

# ---------------------------------------------------------------------------------
# Measurements
# ---------------------------------------------------------------------------------


def to_gray(img: np.ndarray) -> np.ndarray:
    if img.ndim == 2:
        return img
    if img.shape[2] == 4:
        return cv2.cvtColor(img, cv2.COLOR_RGBA2GRAY)
    return cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)


def blur_score(gray: np.ndarray, grid: int = 8) -> float:
    """Sharpness: median Laplacian variance over the sharpest half of the content tiles.

    A plain whole-page Laplacian variance mostly measures how much white paper the
    page has. Scoring only tiles that contain ink makes the number comparable
    between a sparse receipt and a dense invoice. The 3x3 median filter first stops
    salt-and-pepper noise from passing as sharp edges.
    """
    g = cv2.medianBlur(gray, 3)
    lap = cv2.Laplacian(g, cv2.CV_64F)
    h, w = g.shape
    th, tw = max(h // grid, 1), max(w // grid, 1)
    scores: list[float] = []
    for i in range(grid):
        for j in range(grid):
            tile = g[i * th : (i + 1) * th, j * tw : (j + 1) * tw]
            if tile.size == 0 or tile.std() < 12:  # blank paper
                continue
            scores.append(float(lap[i * th : (i + 1) * th, j * tw : (j + 1) * tw].var()))
    if not scores:
        return 0.0
    scores.sort()
    return round(float(np.median(scores[len(scores) // 2 :])), 1)


def contrast(gray: np.ndarray) -> float:
    """Spread between ink and paper (1st to 99th percentile), 0-255."""
    lo, hi = np.percentile(gray, [1, 99])
    return round(float(hi - lo), 1)


def noise_level(gray: np.ndarray) -> tuple[float, float]:
    """(speckle fraction, Gaussian sigma) measured on paper, away from ink.

    Sigma uses Immerkaer's estimator (|I * L| for a 3x3 Laplacian-difference kernel),
    which ignores smooth shading. Speckle is the fraction of isolated dark pixels
    that a 3x3 median removes.
    """
    ink = cv2.dilate((cv2.medianBlur(gray, 5) < 160).astype(np.uint8), np.ones((9, 9), np.uint8))
    paper = ink == 0
    if paper.sum() < 1000:
        return 0.0, 0.0
    kernel = np.array([[1, -2, 1], [-2, 4, -2], [1, -2, 1]], np.float32)
    resp = np.abs(cv2.filter2D(gray.astype(np.float32), -1, kernel))
    sigma = float(np.sqrt(np.pi / 2) * resp[paper].mean() / 6.0)
    med = cv2.medianBlur(gray, 3)
    speckle = float(((gray.astype(np.int16) - med.astype(np.int16) < -60) & paper).sum() / paper.sum())
    return round(speckle, 5), round(sigma, 2)


# ---------------------------------------------------------------------------------
# Geometry
# ---------------------------------------------------------------------------------


def rotate90(img: np.ndarray, deg_cw: int) -> tuple[np.ndarray, np.ndarray]:
    """Rotate by a multiple of 90 degrees clockwise. Returns (image, 3x3 matrix)."""
    h, w = img.shape[:2]
    deg_cw %= 360
    if deg_cw == 90:
        return cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE), np.array([[0, -1, h], [1, 0, 0], [0, 0, 1]], float)
    if deg_cw == 180:
        return cv2.rotate(img, cv2.ROTATE_180), np.array([[-1, 0, w], [0, -1, h], [0, 0, 1]], float)
    if deg_cw == 270:
        return cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE), np.array([[0, 1, 0], [-1, 0, w], [0, 0, 1]], float)
    return img, np.eye(3)


def rotate_bound(img: np.ndarray, angle: float, border: int = 255) -> tuple[np.ndarray, np.ndarray]:
    """Rotate counter-clockwise by ``angle`` degrees, growing the canvas so no corner is cut."""
    h, w = img.shape[:2]
    cx, cy = w / 2, h / 2
    m = cv2.getRotationMatrix2D((cx, cy), angle, 1.0)
    cos, sin = abs(m[0, 0]), abs(m[0, 1])
    nw, nh = int(h * sin + w * cos + 0.5), int(h * cos + w * sin + 0.5)
    m[0, 2] += nw / 2 - cx
    m[1, 2] += nh / 2 - cy
    out = cv2.warpAffine(img, m, (nw, nh), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT, borderValue=border)
    return out, np.vstack([m, [0, 0, 1]])


def estimate_skew(gray: np.ndarray, max_angle: float = 15.0) -> float:
    """Angle (degrees, CCW positive) that makes text rows horizontal.

    Projection-profile method: rotate the binarized page through candidate angles and
    keep the one whose horizontal ink profile has the sharpest peaks (rows of text
    separated by clean gaps). Coarse 0.5 degree sweep, then a 0.05 degree refinement,
    on a page downscaled to 1000 px. Works with noise, tables and sparse text, where
    Hough lines or minAreaRect break.
    """
    h, w = gray.shape
    scale = min(1.0, 1000 / max(h, w))
    small = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else gray
    _, bw = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    bw = cv2.medianBlur(bw, 3)  # drop isolated speckles
    if bw.mean() < 0.5:  # no ink
        return 0.0
    sh, sw = bw.shape
    center = (sw / 2, sh / 2)

    def score(angle: float) -> float:
        m = cv2.getRotationMatrix2D(center, angle, 1.0)
        r = cv2.warpAffine(bw, m, (sw, sh), flags=cv2.INTER_NEAREST, borderValue=0)
        proj = r.sum(axis=1, dtype=np.float64)
        return float(np.sum(np.diff(proj) ** 2))

    coarse = np.arange(-max_angle, max_angle + 1e-9, 0.5)
    best = float(max(coarse, key=score))
    fine = np.arange(best - 0.5, best + 0.5 + 1e-9, 0.05)
    return round(float(max(fine, key=score)), 2)


# ---------------------------------------------------------------------------------
# Photometric cleanup
# ---------------------------------------------------------------------------------


def normalize_background(gray: np.ndarray) -> np.ndarray:
    """Flatten the paper to white: removes shadows, gradients and grey stock."""
    k = max(15, (min(gray.shape) // 60) | 1)
    bg = cv2.dilate(gray, cv2.getStructuringElement(cv2.MORPH_RECT, (k, k)))
    bg = cv2.medianBlur(bg, 21)
    flat = cv2.divide(gray, np.maximum(bg, 1), scale=255)
    lo = float(np.percentile(flat, 0.5))
    if lo < 250:
        flat = np.clip((flat.astype(np.float32) - lo) * (255.0 / (255.0 - lo)), 0, 255).astype(np.uint8)
    return flat


def unsharp(gray: np.ndarray, amount: float = 0.8, sigma: float = 2.0) -> np.ndarray:
    soft = cv2.GaussianBlur(gray, (0, 0), sigma)
    return cv2.addWeighted(gray, 1 + amount, soft, -amount, 0)


# ---------------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------------


@dataclass
class Preprocessed:
    image: np.ndarray  # grayscale uint8: what Tesseract reads
    matrix: np.ndarray  # 3x3: original rendered px -> processed px
    quality: PageQuality

    def to_original(self, x0: float, y0: float, x1: float, y1: float) -> tuple[float, float, float, float]:
        """Map a processed-image box back to the original rendered page (axis-aligned hull)."""
        inv = np.linalg.inv(self.matrix)
        pts = np.array([[x0, x1, x0, x1], [y0, y0, y1, y1], [1, 1, 1, 1]], float)
        o = inv @ pts
        return float(o[0].min()), float(o[1].min()), float(o[0].max()), float(o[1].max())


def preprocess(img: np.ndarray, settings: Settings, orientation_fn=None) -> Preprocessed:
    """Run the full cleanup on one rendered page (RGB or grayscale, ~300 dpi).

    ``orientation_fn(gray) -> (deg_cw, confidence, method)`` is injected by the OCR
    module (it needs Tesseract); tests can pass a stub.
    """
    steps: list[str] = []
    gray = to_gray(img)
    matrix = np.eye(3)
    contrast_before = contrast(gray)
    sharpness = blur_score(gray)
    blurry = sharpness < settings.blur_threshold
    severe = sharpness < settings.severe_blur_threshold
    steps.append(f"blur_score={sharpness}")

    # Denoise BEFORE background normalization. The division in normalize_background
    # amplifies noise wherever the paper is dark (shadows), which on the synthetic
    # "combo" scan dropped OCR word recall from 0.99 to 0.27. Always denoise: JPEG
    # blocking and sensor grain both break Tesseract's binarization, and only part of
    # that noise shows up in any per-pixel estimate. Non-local means keeps stroke
    # edges and costs ~0.2 s per 300 dpi page.
    speckle, sigma = noise_level(gray)
    work = gray
    if speckle > 0.0005:
        work = cv2.medianBlur(work, 3)
        steps.append(f"despeckled({speckle:.4f})")
    strength = float(np.clip(6 + 1.5 * sigma, 8, 25))
    work = cv2.fastNlMeansDenoising(work, None, h=strength, templateWindowSize=7, searchWindowSize=21)
    steps.append(f"denoised(sigma={sigma:.1f},h={strength:.0f})")

    work = normalize_background(work)
    steps.append("background_normalized")

    rotation, rot_conf, rot_method = 0, None, None
    if orientation_fn is not None:
        rotation, rot_conf, rot_method = orientation_fn(work)
        if rotation:
            work, m = rotate90(work, rotation)
            matrix = m @ matrix
            steps.append(f"rotated_{rotation}_cw")

    skew = estimate_skew(work, settings.deskew_max_angle)
    if abs(skew) >= 0.15:
        work, m = rotate_bound(work, skew)
        matrix = m @ matrix
        steps.append(f"deskewed_{skew:+.2f}deg")
    else:
        skew = 0.0

    if settings.clahe:
        work = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(work)
        steps.append("clahe")

    if blurry:
        work = unsharp(work)
        steps.append("unsharp_mask")

    if settings.binarize:
        work = cv2.adaptiveThreshold(work, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 15)
        steps.append("binarized")

    quality = PageQuality(
        blur_score=sharpness,
        blurry=blurry,
        severely_blurry=severe,
        rotation_deg=rotation,
        orientation_confidence=rot_conf,
        orientation_method=rot_method,
        skew_deg=skew,
        contrast_before=contrast_before,
        contrast_after=contrast(work),
        steps=steps,
    )
    return Preprocessed(image=work, matrix=matrix, quality=quality)
