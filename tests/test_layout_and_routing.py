import numpy as np
import pymupdf
import pytest

from docintel.errors import (
    CorruptDocumentError,
    DocumentTooLargeError,
    EncryptedDocumentError,
    UnsupportedDocumentError,
)
from docintel.ingest import read_document
from docintel.ingest.layout import assemble_lines
from docintel.ingest.loader import load_document, sniff_type
from docintel.ingest.router import _garbage_ratio, route_page
from docintel.models import BBox, Word

from .conftest import case_pdf, make_settings, requires_tesseract


def w(text, x0, y0, x1=None, y1=None, conf=None):
    return Word(text=text, bbox=BBox(x0=x0, y0=y0, x1=x1 or x0 + 6 * len(text), y1=y1 or y0 + 10), conf=conf)


def test_rows_group_by_vertical_overlap_and_mark_columns():
    words = [
        w("Widget", 50, 100.5),
        w("A", 90, 101),
        w("$20.00", 300, 99.8),  # same row, far right => column gap
        w("Subtotal", 50, 130),
        w("$20.00", 300, 130),
    ]
    lines = assemble_lines(words, 1, "digital")
    assert [line.text for line in lines] == ["Widget A  $20.00", "Subtotal  $20.00"]
    assert [line.id for line in lines] == ["p1-l1", "p1-l2"]
    first = lines[0]
    for word, (s, e) in zip(first.words, first.spans, strict=True):
        assert first.text[s:e] == word.text
    assert first.bbox.x0 == 50 and first.bbox.x1 > 300


def test_line_confidence_is_mean_of_words():
    lines = assemble_lines([w("a1", 0, 0, conf=90), w("b2", 20, 0, conf=70)], 2, "ocr")
    assert lines[0].conf == 80.0 and lines[0].id == "p2-l1"


def test_sniff_type():
    assert sniff_type(b"%PDF-1.7 ...") == "pdf"
    assert sniff_type(b"\x89PNG\r\n\x1a\n....") == "png"
    assert sniff_type(b"\xff\xd8\xff\xe0") == "jpeg"
    with pytest.raises(UnsupportedDocumentError):
        sniff_type(b"PK\x03\x04 zip file")


def test_loader_rejects_bad_inputs():
    s = make_settings(max_pages=2)
    with pytest.raises(UnsupportedDocumentError):
        load_document(b"", s)
    with pytest.raises(CorruptDocumentError):
        load_document(b"%PDF-1.7 this is not really a pdf", s)
    big = pymupdf.open()
    for _ in range(3):
        big.new_page()
    with pytest.raises(DocumentTooLargeError):
        load_document(big.tobytes(), s)
    enc = pymupdf.open()
    enc.new_page().insert_text((72, 72), "secret")
    data = enc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="user")
    with pytest.raises(EncryptedDocumentError):
        load_document(data, s)
    with pytest.raises(DocumentTooLargeError):
        load_document(b"%PDF-" + b"0" * (2 * 1024 * 1024), make_settings(max_upload_mb=1))


def test_router_digital_vs_scanned():
    s = make_settings()
    digital, _ = case_pdf("digital_classic_a")
    scanned, _ = case_pdf("scan_classic_clean")
    d = load_document(digital, s)
    r = route_page(d.pdf[0], s)
    assert r.route == "digital" and r.text_layer_words > 20 and "text layer" in r.reason
    sc = load_document(scanned, s)
    r = route_page(sc.pdf[0], s)
    assert r.route == "scanned" and r.image_coverage > 0.95


def test_router_blank_page_and_force_ocr():
    blank = pymupdf.open()
    blank.new_page()
    s = make_settings()
    r = route_page(load_document(blank.tobytes(), s).pdf[0], s)
    assert r.route == "scanned" and "no text layer" in r.reason
    digital, _ = case_pdf("digital_classic_a")
    forced = make_settings(force_ocr=True)
    assert route_page(load_document(digital, forced).pdf[0], forced).route == "scanned"


def test_garbage_ratio_detects_unmapped_glyphs():
    assert _garbage_ratio("Invoice total") == 0
    assert _garbage_ratio("\ufffd\ufffd\ufffdab") > 0.5
    assert _garbage_ratio("\ue000\ue001\ue002 x") > 0.5  # private-use area


def test_digital_read_has_no_ocr():
    s = make_settings()
    data, truth = case_pdf("digital_receipt_dr")
    doc = read_document(load_document(data, s), s)
    assert doc.kind == "digital"
    text = "\n".join(line.text for line in doc.lines)
    assert truth["fields"]["invoice_number"] in text
    assert all(line.source == "digital" and line.conf is None for line in doc.lines)


@requires_tesseract
def test_image_upload_is_wrapped_and_ocrd():
    import cv2

    s = make_settings()
    data, truth = case_pdf("digital_classic_a")
    page = pymupdf.open(stream=data, filetype="pdf")[0]
    pix = page.get_pixmap(dpi=200, colorspace=pymupdf.csGRAY)
    gray = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
    _, png = cv2.imencode(".png", gray)
    loaded = load_document(png.tobytes(), s)
    assert loaded.source_type == "png" and loaded.page_count == 1
    doc = read_document(loaded, s)
    assert doc.kind == "scanned"
    assert truth["fields"]["invoice_number"] in "\n".join(line.text for line in doc.lines)
