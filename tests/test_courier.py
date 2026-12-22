"""The Dominican courier ticket: the documents themselves, reading photos of them, and the checks they need."""

import json
import random

import cv2
import numpy as np
import pytest

from docintel.assessment import assess
from docintel.cli import main as cli_main
from docintel.config import Settings
from docintel.extract.schema import LLMExtraction
from docintel.ingest import load_document, ocr, read_document
from docintel.ingest.ocr import repair_amounts
from docintel.ingest.preprocess import (
    Preprocessed,
    RowShape,
    estimate_row_shape,
    find_paper,
    preprocess,
    straighten_rows,
)
from docintel.models import BBox, Word
from docintel.pipeline import Pipeline
from docintel.synth import courier_cases, render_case
from docintel.synth.courier import COLS, COURIERS, check_digit_rnc, make_courier_invoice, ticket_lines

from .conftest import doc_from_rows, field, make_settings, requires_tesseract

CASES = {c.case_id: c for c in courier_cases()}


# -- the documents ------------------------------------------------------------------------


def test_a_hundred_different_tickets_whose_numbers_add_up():
    seen = set()
    for case in CASES.values():
        inv = make_courier_invoice(random.Random(case.seed), packages=case.n_items, discount=case.discount,
                                   defects=case.defects)  # fmt: skip
        seen.add((inv.ncf, inv.customer, inv.total))
        lines = sum(c.amount for c in inv.charges)
        taxes = sum(c.itbis for c in inv.charges)
        adds_up = lines == inv.subtotal and taxes == inv.itbis and inv.subtotal - inv.discount + inv.itbis == inv.total
        assert adds_up == (not case.must_review or inv.defects == ["missing_number"]), case.case_id
        assert all(len(t) <= COLS + 2 for t in ticket_lines(inv))
    assert len(seen) == 100
    kinds = [c.case_id.split("_")[2] for c in CASES.values()]
    assert {k: kinds.count(k) for k in set(kinds)} == {"digital": 30, "scan": 30, "photo": 30, "error": 10}


def test_identity_numbers_belong_to_nobody():
    for _, _, rnc, *_ in COURIERS:
        assert rnc.startswith("9") and rnc[8] == check_digit_rnc(rnc[:8])
    for seed in range(200):
        inv = make_courier_invoice(random.Random(seed))
        assert inv.document.startswith(("CEDULA 999", "RNC 900"))


def test_same_seed_same_file():
    for case_id in ("courier_001_digital", "courier_003_photo"):
        assert render_case(CASES[case_id])[1] == render_case(CASES[case_id])[1]
    assert render_case(CASES["courier_003_photo"])[0] == render_case(CASES["courier_003_photo"])[0]


def test_cli_makes_the_demo_set(tmp_path, capsys):
    out = tmp_path / "courier"
    assert cli_main(["synth", "--set", "courier", "--count", "4", "--out", str(out)]) == 0
    assert "4 documents" in capsys.readouterr().out
    docs = json.loads((out / "manifest.json").read_text())["documents"]
    assert [d["kind"] for d in docs] == ["digital", "scanned", "photo", "digital"]
    assert (out / "courier_003_photo.jpg").exists()
    assert cli_main(["synth", "--set", "courier", "--count", "0", "--out", str(out)]) == 2


# -- reading photos -------------------------------------------------------------------------


@requires_tesseract
@pytest.mark.parametrize("case_id", ["courier_003_photo", "courier_009_photo"])
def test_a_phone_photo_is_read_correctly(case_id):
    data, truth = render_case(CASES[case_id])
    result = Pipeline(make_settings()).process(data, f"{case_id}.jpg")
    steps = " ".join(result.pages[0].quality.steps)
    assert "paper_flattened" in steps and "rows_straightened" in steps
    values = result.values()
    for name in ("vendor_name", "invoice_number", "invoice_date", "subtotal", "tax_amount", "total"):
        assert values[name] == truth["fields"][name], name
    assert [i.amount for i in result.line_items] == [i["amount"] for i in truth["line_items"]]
    # The highlight boxes point into the original photo, not into the straightened copy.
    page, box = result.pages[0], result.fields["total"].citation.bbox
    assert 0 < box.x0 < box.x1 < page.width_pt and page.height_pt / 2 < box.y0 < box.y1 < page.height_pt


@requires_tesseract
def test_photos_are_not_enlarged():
    data, _ = render_case(CASES["courier_006_photo"])  # 4032 x 3024 px
    settings = make_settings()
    loaded = load_document(data, settings)
    seen = []

    def spy(image, *args, **kwargs):
        seen.append(image.size)
        return [], preprocess(np.full((50, 50), 255, np.uint8), settings).quality

    with pytest.MonkeyPatch.context() as m:
        m.setattr("docintel.ingest.ocr_page", spy)
        read_document(loaded, settings)
    assert 7e6 < seen[0] <= 8.6e6


def _text_page(h: int = 1400, w: int = 900) -> np.ndarray:
    page = np.full((h, w), 255, np.uint8)
    for i, y in enumerate(range(80, h - 60, 40)):
        cv2.putText(page, f"FLETE AEREO {i:02d} PRIORITY"[: 14 + i % 7], (40, y), cv2.FONT_HERSHEY_SIMPLEX, 0.9, 0, 2)
        cv2.putText(page, f"{i * 7}.00", (w - 180, y), cv2.FONT_HERSHEY_SIMPLEX, 0.9, 0, 2)
    return page


def test_curled_rows_are_straightened():
    bent = straighten_rows(_text_page(), RowShape(bend=-18.0, fan=6.0))
    shape = estimate_row_shape(bent)
    assert shape.bend == pytest.approx(18.0, abs=3) and shape.fan == pytest.approx(-6.0, abs=3)
    assert not estimate_row_shape(_text_page())  # straight pages are left alone


def test_boxes_map_back_through_the_curve():
    shape = RowShape(bend=30.0, fan=8.0, tilt=5.0)
    bent = np.full((1400, 900), 255, np.uint8)
    cv2.rectangle(bent, (800, 1000), (830, 1010), 0, -1)
    straight = straighten_rows(bent, shape)
    ys, xs = np.nonzero(straight < 100)
    quality = preprocess(np.full((50, 50), 255, np.uint8), make_settings()).quality
    pre = Preprocessed(image=straight, matrix=np.eye(3), quality=quality, rows=shape)
    x0, y0, x1, y1 = pre.to_original(float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max()))
    assert (x0, x1) == (800, 830)
    assert y0 == pytest.approx(1000, abs=5) and y1 == pytest.approx(1010, abs=5)


def test_paper_is_found_only_when_there_is_a_desk():
    page = cv2.resize(_text_page(), (600, 933))
    assert find_paper(page) is None  # a scan fills the page
    scene = np.full((1300, 1000), 90, np.uint8)
    scene[180:1113, 200:800] = np.minimum(page, 225)
    corners = find_paper(scene)
    assert corners == pytest.approx(np.array([[200, 180], [800, 180], [800, 1113], [200, 1113]]), abs=12)


@pytest.mark.parametrize(
    ("read", "meant"),
    [
        ("RD$2, 764.36", "RD$2,764.36"),
        ("RD$3 010.96", "RD$3,010.96"),
        ("RD$6 ,450.63", "RD$6,450.63"),
        ("184 .35 E", "184.35 E"),
        ("RDSO.00", "RD$0.00"),
        ("RD$S05.04", "RD$505.04"),
        ("RD$O . 00", "RD$0.00"),
        ("RD$612 48", "RD$612.48"),
        # and what must not change
        ("REDES 20", "REDES 20"),
        ("LBS 3.40", "LBS 3.40"),
        ("2 100.00", "2 100.00"),
        ("48.87  271.50", "48.87 271.50"),
    ],
)
def test_split_and_confused_amounts(read, meant):
    words, x = [], 0.0
    for token in read.split(" "):
        if not token:
            x += 60
            continue
        words.append(Word(text=token, bbox=BBox(x0=x, y0=0, x1=x + 10 * len(token), y1=20), conf=90))
        x += 10 * len(token) + 8
    assert " ".join(w.text for w in repair_amounts(words)) == meant


def test_a_cut_total_is_read_again_at_other_sizes(monkeypatch):
    """Tesseract read "TOTAL  RD$3" where RD$3,506.28 is printed."""

    def word(text, x0, x1, y):
        return Word(text=text, bbox=BBox(x0=x0, y0=y, x1=x1, y1=y + 24), conf=90)

    image = np.full((200, 700), 255, np.uint8)
    image[104:124, 400:600] = 0
    words = [word("ITBIS", 20, 100, 20), word("RD$374.53", 440, 600, 20), word("TOTAL", 20, 100, 100),
             word("RD$3", 400, 460, 100)]  # fmt: skip
    readings = {2.0: "RD$3,506.28", 1.6: "RD$3,506.28", 1.3: "RD$8,506.28", 0.7: "RD$3"}
    monkeypatch.setattr(ocr, "_read_line", lambda crop, left, top, k, s: [word(readings[k], left, 600, 100)])
    out, completed = ocr.complete_amounts(image, words, make_settings())
    assert completed == 1
    assert sorted(w.text for w in out) == ["ITBIS", "RD$3,506.28", "RD$374.53", "TOTAL"]

    readings.update(dict.fromkeys(readings, "RD$3"))  # still cut: nothing is invented
    assert ocr.complete_amounts(image, words, make_settings()) == (words, 0)


# -- understanding ---------------------------------------------------------------------------

ROWS = [
    "CARIBE EXPRESS BOX SRL",
    "RNC 900000046",
    "CE-000123",
    "ANA LUCIA REYES SANTANA",
    "CEDULA 99900000019",
    "FACTURA VENTA  FTBVI-000555",
    "FECHA  2026.11.18",
    "NCF  E320000000077",
    "VALIDA HASTA  2027-12-31",
    "DESCRIPCION  ITBIS  VALOR",
    "CEMIA001000001 - LBS 3.40",
    "FLETE AEREO PRIORITY  48.87  271.50",
    "AIRPORT FEE  0.00  30.25 E",
    "SUB-TOTAL  RD$301.75",
    "ITBIS  RD$48.87",
    "TOTAL  RD$350.62",
]


def _answer(freight: str = "271.50", **fields) -> dict:
    base = {
        "vendor_name": field(value=ROWS[0], line_ids=["p1-l1"]),
        "customer_name": field(value=ROWS[3], line_ids=["p1-l4"]),
        "invoice_number": field(value="FTBVI-000555", line_ids=["p1-l6"]),
        "invoice_date": field(value="2026.11.18", line_ids=["p1-l7"]),
        "currency": field(value="RD$", line_ids=["p1-l16"]),
        "subtotal": field(value="RD$301.75", line_ids=["p1-l14"]),
        "tax_amount": field(value="RD$48.87", line_ids=["p1-l15"]),
        "total": field(value="RD$350.62", line_ids=["p1-l16"]),
    }

    def row(n: int, description: str, tax: str, amount: str) -> dict:
        return {"line_ids": [f"p1-l{n}"], "description": description, "quantity": "", "unit_price": "", "tax": tax,
                "amount": amount}  # fmt: skip

    return {
        "document_type": "invoice",
        "fields": base | fields,
        "line_items": [
            row(11, "CEMIA001000001 - LBS 3.40", "", ""),  # models list the package as an item
            row(12, "FLETE AEREO PRIORITY", "48.87", freight),
            row(13, "AIRPORT FEE", "0.00", "30.25"),
        ],
        "notes": "",
    }


def test_the_package_row_is_not_an_item():
    a = assess(LLMExtraction.model_validate(_answer()), doc_from_rows(ROWS), make_settings())
    assert [(i.index, i.description, i.tax) for i in a.line_items] == [
        (1, "FLETE AEREO PRIORITY", "48.87"),
        (2, "AIRPORT FEE", "0.00"),
    ]
    assert a.decision.status == "auto_approved", a.decision.reasons


def test_a_wrong_line_is_caught_even_when_a_row_has_no_amount():
    """The package row used to switch the sum check off, and a wrong invoice could be approved."""
    rows = [r.replace("271.50", "321.50") for r in ROWS]
    a = assess(LLMExtraction.model_validate(_answer("321.50")), doc_from_rows(rows), make_settings())
    assert a.decision.status == "needs_review"
    assert "math_mismatch" in {r.code for r in a.decision.hard_reasons}


@pytest.mark.parametrize("case_id", [c for c in CASES if c.endswith("_error")][::3])
def test_planted_errors_go_to_a_person(case_id):
    data, _ = render_case(CASES[case_id])
    result = Pipeline(Settings(_env_file=None, llm_provider="rules", log_json=False)).process(data, case_id)
    assert result.decision.status == "needs_review"


def test_digital_tickets_are_exact_without_a_model():
    pipeline = Pipeline(make_settings())
    for case_id in ("courier_001_digital", "courier_004_digital", "courier_007_digital"):
        data, truth = render_case(CASES[case_id])
        result = pipeline.process(data, case_id)
        assert result.values() == truth["fields"], case_id
        assert result.decision.status == "auto_approved"


def test_a_wrapped_description_and_a_rate_on_some_lines():
    rows = [
        *ROWS[:12],
        "IMPUESTOS ADUANALES",
        "(DGA) PAGADOS POR",
        "CUENTA DEL CLIENTE  0.00  30.25 E",
        *ROWS[13:],
        "GRAVADO 18%  RD$271.50",
    ]
    answer = _answer(
        subtotal=field(value="RD$301.75", line_ids=["p1-l16"]),
        tax_amount=field(value="RD$48.87", line_ids=["p1-l17"]),
        tax_rate=field(value="18%", line_ids=["p1-l19"]),
        total=field(value="RD$350.62", line_ids=["p1-l18"]),
        currency=field(value="RD$", line_ids=["p1-l18"]),
    )
    answer["line_items"][2] |= {
        "description": "IMPUESTOS ADUANALES (DGA) PAGADOS POR CUENTA DEL CLIENTE",
        "line_ids": ["p1-l15"],
    }
    a = assess(LLMExtraction.model_validate(answer), doc_from_rows(rows), make_settings())
    assert a.decision.status == "auto_approved", a.decision.reasons
    assert a.line_items[1].citation.line_ids == ["p1-l15", "p1-l13", "p1-l14"]

    answer["line_items"][2]["description"] = "SEGURO DE CARGA INTERNACIONAL PREMIUM"  # not printed anywhere
    a = assess(LLMExtraction.model_validate(answer), doc_from_rows(rows), make_settings())
    assert "ungrounded_value" in {r.code for r in a.decision.hard_reasons}
