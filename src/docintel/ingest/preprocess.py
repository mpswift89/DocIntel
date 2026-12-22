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
from functools import cache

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


def _edge_support(img: np.ndarray, near_edge: np.ndarray, a: np.ndarray, b: np.ndarray, quad: np.ndarray) -> float:
    """Share of the side a-b that lies on a real edge with something darker outside it."""
    h, w = img.shape
    pts = a + np.linspace(0.04, 0.96, 60)[:, None] * (b - a)
    out = pts - quad.mean(axis=0)
    normal = np.array([b[1] - a[1], a[0] - b[0]], np.float32)
    normal /= np.linalg.norm(normal) + 1e-6
    if (out.mean(axis=0) @ normal) < 0:
        normal = -normal

    def at(source: np.ndarray, p: np.ndarray) -> np.ndarray:
        x, y = np.round(p[:, 0]).astype(int), np.round(p[:, 1]).astype(int)
        ok = (x >= 0) & (x < w) & (y >= 0) & (y < h)
        return np.where(ok, source[y.clip(0, h - 1), x.clip(0, w - 1)].astype(float), np.nan)

    darker = at(img, pts - 12 * normal) - at(img, pts + 12 * normal) > 5  # NaN (outside the photo) is False
    return float(np.mean((at(near_edge, pts) > 0) & darker))


def find_paper(gray: np.ndarray) -> np.ndarray | None:
    """Corners of a sheet photographed on a darker surface (TL, TR, BR, BL), or None.

    A scan fills its page, so nothing around it is darker and this returns None: scans keep the affine path.
    """
    h, w = gray.shape
    f = min(1.0, 800 / max(h, w))
    small = cv2.GaussianBlur(cv2.resize(gray, None, fx=f, fy=f, interpolation=cv2.INTER_AREA), (0, 0), 2)
    # Close the print, so text does not cut the sheet into pieces.
    closed = cv2.morphologyEx(small, cv2.MORPH_CLOSE, np.ones((17, 17), np.uint8))
    area = closed.size
    edges = cv2.dilate(cv2.Canny(closed, 15, 45), np.ones((3, 3), np.uint8))
    near_edge = cv2.dilate(edges, np.ones((9, 9), np.uint8))
    _, otsu = cv2.threshold(closed, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    best: tuple[float, np.ndarray] | None = None
    for mask in (otsu, edges):
        contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            hull = cv2.convexHull(contour)
            size = cv2.contourArea(hull)
            if not 0.12 * area <= size <= 0.93 * area:
                continue
            peri = cv2.arcLength(hull, True)
            for eps in (0.01, 0.02, 0.03, 0.05):
                quad = cv2.approxPolyDP(hull, eps * peri, True)
                if len(quad) <= 4:
                    break
            if len(quad) != 4 or abs(cv2.contourArea(quad) - size) > 0.06 * size:
                continue
            quad = quad.reshape(4, 2).astype(np.float32)
            support = min(_edge_support(closed, near_edge, quad[k], quad[(k + 1) % 4], quad) for k in range(4))
            if support >= 0.6 and (best is None or support * size > best[0]):
                best = (support * size, quad / f)
    if best is None:
        return None
    pts = best[1][np.argsort(np.arctan2(*(best[1] - best[1].mean(axis=0)).T[::-1]))]  # clockwise from the left
    return np.roll(pts, -int(np.argmin(pts.sum(axis=1))), axis=0)


def flatten_paper(gray: np.ndarray, corners: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Crop the sheet and undo the camera's perspective. Returns (image, 3x3 matrix)."""
    tl, tr, br, bl = corners
    w = int(max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl)))
    h = int(max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr)))
    inset = 0.006 * w  # leave the dark edge of the sheet out
    target = np.array([[-inset, -inset], [w + inset, -inset], [w + inset, h + inset], [-inset, h + inset]], np.float32)
    m = cv2.getPerspectiveTransform(corners.astype(np.float32), target)
    return cv2.warpPerspective(gray, m, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE), m


@dataclass(frozen=True)
class RowShape:
    """How text rows deviate from horizontal, in pixels at the sides (x and y run from -1 to 1).

    ``bend``: rows sag or arch (a curled ticket). ``fan``: rows tilt one way at the top and the other way at the
    bottom (a camera that was not parallel to the paper). ``tilt``: what estimate_skew left over.
    """

    bend: float = 0.0
    fan: float = 0.0
    tilt: float = 0.0

    def offset(self, x, y):
        return self.bend * x**2 + self.fan * x * y + self.tilt * x

    def __bool__(self) -> bool:
        return bool(self.bend or self.fan or self.tilt)


def straighten_rows(gray: np.ndarray, shape: RowShape) -> np.ndarray:
    h, w = gray.shape
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    dy = shape.offset(2 * xx / max(w - 1, 1) - 1, 2 * yy / max(h - 1, 1) - 1)
    return cv2.remap(
        gray, xx, (yy + dy).astype(np.float32), cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=255
    )


def estimate_row_shape(gray: np.ndarray) -> RowShape:
    """Same idea as estimate_skew: the right shape gives the sharpest row profile. Needs no visible paper edge."""
    h, w = gray.shape
    f = min(1.0, 1000 / max(h, w))
    small = cv2.resize(gray, None, fx=f, fy=f, interpolation=cv2.INTER_AREA) if f < 1 else gray
    _, ink = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    # Letters only: the edge of the paper, creases and the desk would outvote the text.
    _count, labels, stats, _ = cv2.connectedComponentsWithStats(ink)
    size = stats[:, cv2.CC_STAT_HEIGHT]
    letter = (size >= 4) & (size <= 0.035 * h * f) & (stats[:, cv2.CC_STAT_WIDTH] <= 0.12 * w * f)
    letter[0] = False
    if letter.sum() < 60:
        return RowShape()
    paper = np.where(letter[labels], 0, 255).astype(np.uint8)
    rows, cols = np.nonzero(letter[labels])
    x = (2 * cols / max(paper.shape[1] - 1, 1) - 1).astype(np.float32)
    y = (2 * rows / max(paper.shape[0] - 1, 1) - 1).astype(np.float32)
    limit = 0.04 * paper.shape[1]

    @cache
    def score(shape: RowShape) -> float:
        profile = np.bincount(np.round(rows - shape.offset(x, y) + 2 * limit * 3).astype(int)).astype(np.float64)
        return float(np.sum(profile**2))  # rows on top of each other: high peaks, empty gaps

    grid = np.arange(-limit, limit + 0.01, 3.0)
    best = max((RowShape(b, k, t) for b in grid for k in grid[::2] for t in (-4.0, 0.0, 4.0)), key=score)
    for step, reach in ((1.0, 4.0), (0.5, 1.0)):
        around = np.arange(-reach, reach + 0.01, step)
        for _ in range(2):
            best = max((RowShape(best.bend + d, best.fan, best.tilt + e) for d in around for e in around), key=score)
            best = max((RowShape(best.bend, best.fan + d, best.tilt) for d in around), key=score)
    if score(best) < 1.05 * score(RowShape()):  # already straight
        return RowShape()
    return RowShape(*(round(float(v) / f, 1) for v in (best.bend, best.fan, best.tilt)))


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
    rows: RowShape = RowShape()  # applied after the matrix, see straighten_rows

    def to_original(self, x0: float, y0: float, x1: float, y1: float) -> tuple[float, float, float, float]:
        """Map a processed-image box back to the original rendered page (axis-aligned hull)."""
        inv = np.linalg.inv(self.matrix)
        xs, ys = np.array([x0, x1, x0, x1], float), np.array([y0, y0, y1, y1], float)
        h, w = self.image.shape[:2]
        ys = ys + self.rows.offset(2 * xs / max(w - 1, 1) - 1, 2 * ys / max(h - 1, 1) - 1)
        pts = np.array([xs, ys, [1, 1, 1, 1]], float)
        o = inv @ pts
        o = o / o[2]
        return float(o[0].min()), float(o[1].min()), float(o[0].max()), float(o[1].max())


def preprocess(img: np.ndarray, settings: Settings, orientation_fn=None, photo: bool = False) -> Preprocessed:
    """Run the full cleanup on one rendered page (RGB or grayscale, ~300 dpi).

    ``orientation_fn(gray) -> (deg_cw, confidence, method)`` is injected by the OCR
    module (it needs Tesseract); tests can pass a stub. ``photo``: the page came from a camera, not a scanner.
    """
    steps: list[str] = []
    gray = to_gray(img)
    matrix = np.eye(3)
    corners = find_paper(gray)
    if corners is not None:
        gray, matrix = flatten_paper(gray, corners)
        steps.append("paper_flattened")
    contrast_before = contrast(gray)
    sharpness = blur_score(gray)
    # A camera spreads the same text over fewer pixels, in less light: its scores sit on a lower scale.
    photo = photo or corners is not None
    blurry = sharpness < (settings.photo_blur_threshold if photo else settings.blur_threshold)
    severe = sharpness < (settings.photo_severe_blur_threshold if photo else settings.severe_blur_threshold)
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

    rows = estimate_row_shape(work)
    if rows:
        work = straighten_rows(work, rows)
        steps.append(f"rows_straightened(bend={rows.bend:+.0f}px,fan={rows.fan:+.0f}px,tilt={rows.tilt:+.0f}px)")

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
    return Preprocessed(image=work, matrix=matrix, quality=quality, rows=rows)
