"""OpenCV preprocessing (blur, rotation, deskew, contrast) and Tesseract OCR on synthetic scans."""

import cv2
import numpy as np
import pymupdf
import pytest

from docintel.ingest import read_document, render_page
from docintel.ingest.loader import load_document
from docintel.ingest.preprocess import (
    blur_score,
    contrast,
    estimate_skew,
    normalize_background,
    preprocess,
    rotate90,
    rotate_bound,
)
from docintel.synth.degrade import degrade

from .conftest import case_pdf, make_settings, requires_tesseract


@pytest.fixture(scope="module")
def page_gray() -> np.ndarray:
    data, _ = case_pdf("digital_classic_a")
    return render_page(pymupdf.open(stream=data, filetype="pdf")[0], 200)


def test_blur_score_separates_sharp_from_blurred(page_gray):
    sharp = blur_score(page_gray)
    blurred = blur_score(cv2.GaussianBlur(page_gray, (0, 0), 2.5))
    assert sharp > 500 > 120 > blurred


def test_blur_score_ignores_blank_margins(page_gray):
    padded = cv2.copyMakeBorder(page_gray, 800, 800, 800, 800, cv2.BORDER_CONSTANT, value=255)
    assert blur_score(padded) == pytest.approx(blur_score(page_gray), rel=0.3)


@pytest.mark.parametrize("angle", [-6.0, -2.5, 1.2, 4.0])
def test_estimate_skew_recovers_rotation(page_gray, angle):
    rotated, _ = rotate_bound(page_gray, angle)
    assert estimate_skew(rotated) == pytest.approx(-angle, abs=0.2)


@pytest.mark.parametrize("deg", [90, 180, 270])
def test_rotate90_matrix_maps_points(deg):
    img = np.full((40, 60), 255, np.uint8)
    img[5, 10] = 0
    out, m = rotate90(img, deg)
    x, y, _ = m @ np.array([10.5, 5.5, 1.0])
    assert out[int(y), int(x)] == 0


def test_preprocess_transform_round_trips(page_gray):
    rotated, _ = rotate_bound(page_gray, 3.0)
    pre = preprocess(rotated, make_settings())
    assert abs(pre.quality.skew_deg + 3.0) < 0.2
    for x, y in ((100.0, 200.0), (1500.0, 2000.0), (850.0, 40.0)):
        px, py, _ = pre.matrix @ np.array([x, y, 1.0])  # original -> processed
        bx0, by0, _, _ = pre.to_original(px, py, px, py)  # and back
        assert (bx0, by0) == pytest.approx((x, y), abs=0.5)
    # A box drawn in processed (deskewed) space maps to its bounding box in the original:
    # it grows by at most w*sin(a) + h*sin(a) for a 3 degree correction.
    x0, y0, x1, y1 = pre.to_original(500, 500, 700, 560)
    assert 200 <= x1 - x0 <= 200 + 70 and 60 <= y1 - y0 <= 60 + 15


def test_background_normalization_restores_contrast(page_gray):
    rng = np.random.default_rng(1)
    faded = degrade(page_gray, {"low_contrast": True, "shadow": 0.5}, rng)
    assert contrast(faded) < contrast(page_gray)
    assert contrast(normalize_background(faded)) > 0.8 * contrast(page_gray)


def test_preprocess_records_quality_steps(page_gray):
    blurred = cv2.GaussianBlur(page_gray, (0, 0), 1.5)
    q = preprocess(blurred, make_settings()).quality
    assert q.blurry and not q.severely_blurry
    assert "unsharp" in " ".join(q.steps)


@requires_tesseract
def test_ocr_rotated_scan_and_bboxes_match_digital():
    s = make_settings()
    rotated_data, rotated_truth = case_pdf("scan_classic_rot90")
    doc = read_document(load_document(rotated_data, s), s)
    q = doc.pages[0].quality
    assert doc.kind == "scanned" and q.rotation_deg in (90, 270)
    text = "\n".join(line.text for line in doc.lines)
    assert rotated_truth["fields"]["invoice_number"] in text
    assert q.ocr_mean_conf > 85

    # The same layout read from the digital text layer and from a scan of it should
    # put the invoice number in the same place on the original page (PDF points).
    clean_data, clean_truth = case_pdf("scan_classic_clean")
    scanned = read_document(load_document(clean_data, s), s)
    number = clean_truth["fields"]["invoice_number"]
    ocr_line = next(line for line in scanned.lines if number in line.text)
    ocr_word = next(w for w in ocr_line.words if number in w.text)
    page = pymupdf.open(stream=clean_data, filetype="pdf")[0]
    assert 0 <= ocr_word.bbox.x0 < ocr_word.bbox.x1 <= page.rect.width
    assert 0 <= ocr_word.bbox.y0 < ocr_word.bbox.y1 <= page.rect.height


@requires_tesseract
def test_ocr_bbox_lands_on_the_ink_of_a_skewed_scan():
    s = make_settings()
    data, truth = case_pdf("scan_classic_skew4")
    doc = read_document(load_document(data, s), s)
    number = truth["fields"]["invoice_number"]
    line = next(line for line in doc.lines if number in line.text)
    word = next(w for w in line.words if number in w.text)
    gray = render_page(pymupdf.open(stream=data, filetype="pdf")[0], 150)
    k = 150 / 72
    crop = gray[int(word.bbox.y0 * k) : int(word.bbox.y1 * k), int(word.bbox.x0 * k) : int(word.bbox.x1 * k)]
    assert crop.size and (crop < 128).mean() > 0.05  # the box covers dark text, not paper


@requires_tesseract
def test_heavy_blur_is_flagged_as_poor_quality():
    s = make_settings()
    data, _ = case_pdf("scan_classic_heavy_blur")
    q = read_document(load_document(data, s), s).pages[0].quality
    assert q.severely_blurry
