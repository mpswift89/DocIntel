"""The short answer format of local models, and the rules that avoid useless second readings. No model needed."""

import json

import httpx
import pytest

from docintel.assessment import assess, worth_a_second_look
from docintel.extract.compact import INSTRUCTIONS, compact_schema, expand
from docintel.extract.schema import LLMExtraction
from docintel.fields import FIELD_NAMES
from docintel.llm.ollama import OllamaProvider
from docintel.pipeline import Pipeline

from .conftest import ScriptedProvider, doc_from_rows, make_settings
from .test_courier import ROWS

FIELDS = [
    "vendor_name | p1-l1 | h | CARIBE EXPRESS BOX SRL",
    "customer_name | p1-l4 | h | ANA LUCIA REYES SANTANA",
    "invoice_number | p1-l6 | h | FTBVI-000555",
    "invoice_date | p1-l7 | h | 2026.11.18",
    "currency | p1-l16 | h | RD$",
    "subtotal | p1-l14 | h | RD$301.75",
    "tax_amount | p1-l15 | h | RD$48.87",
    "total | p1-l16 | h | RD$350.62",
]
ITEMS = [
    "p1-l12 | FLETE AEREO PRIORITY | tax 48.87 | amount 271.50",
    "p1-l13 | AIRPORT FEE | tax 0.00 | amount 30.25 E",
]


def reply(fields=FIELDS, items=ITEMS, **replace) -> dict:
    fields = [replace.get(f.split(" | ")[0], f) for f in fields]
    return {"document_type": "invoice", "fields": [f for f in fields if f], "line_items": list(items)}


def judge(data: dict, rows=ROWS, conf=None):
    return assess(LLMExtraction.model_validate(expand(data)), doc_from_rows(rows, conf=conf), make_settings())


# -- the format --------------------------------------------------------------------------------


def test_a_short_answer_becomes_the_full_one():
    full = expand(reply())
    assert set(full["fields"]) == set(FIELD_NAMES)
    assert full["fields"]["total"] == {"found": True, "line_ids": ["p1-l16"], "value": "RD$350.62",
                                       "confidence": "high"}  # fmt: skip
    assert full["fields"]["due_date"]["found"] is False
    a = judge(reply())
    assert a.decision.status == "auto_approved", a.decision.reasons
    assert [(i.tax, i.amount) for i in a.line_items] == [("48.87", "271.50"), ("0.00", "30.25")]


@pytest.mark.parametrize(
    ("row", "item"),
    [
        ("p1-l2 | Paper | quantity 2 | unit_price $45.00 | amount $90.00", ("Paper", "2", "$45.00", "", "$90.00")),
        ("p1-l2 | Paper | amount: $90.00 | quantity: 2", ("Paper", "2", "", "", "$90.00")),  # any order
        ("p1-l2 | Tax advice | amount $90.00", ("Tax advice", "", "", "", "$90.00")),  # a column name as description
        ("p1-l2 | Pipe | 3 inch | amount $9.00", ("Pipe 3 inch", "", "", "", "$9.00")),  # "|" printed in the text
        ("p1-l2 | Paper | $90.00", ("Paper $90.00", "", "", "", "")),  # no column name: never guessed
    ],
)
def test_item_columns_are_named_not_counted(row, item):
    got = expand({"fields": [], "line_items": [row]})["line_items"][0]
    assert (got["description"], got["quantity"], got["unit_price"], got["tax"], got["amount"]) == item
    assert got["line_ids"] == ["p1-l2"]


def test_broken_answers_lose_trust_not_safety():
    assert expand({}) == expand({"fields": None, "line_items": "x"})
    LLMExtraction.model_validate(expand({}))
    full = expand({"fields": ["total | RD$350.62", "nonsense", "made_up | p1-l1 | h | x", "total | p1-l1 | h | 9"]})
    assert full["fields"]["total"] == {"found": True, "line_ids": [], "value": "RD$350.62", "confidence": "low"}
    assert judge(reply(total="total | RD$350.62")).fields["total"].confidence < 1


def test_the_schema_is_small():
    assert len(json.dumps(compact_schema())) < 600
    assert all(name in INSTRUCTIONS for name in ("quantity", "unit_price", "tax", "amount"))


def test_only_the_local_model_uses_it(settings):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": json.dumps(reply())}, "done": True})

    client = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://ollama")
    pipeline = Pipeline(settings, OllamaProvider(settings, client))
    doc, attempts = doc_from_rows(ROWS), []
    a = pipeline._attempt(doc, "fast", None, attempts)
    assert a.decision.status == "auto_approved"
    assert seen["format"] == compact_schema() and "OUTPUT FORMAT" in seen["messages"][0]["content"]
    assert 1000 < seen["options"]["num_predict"] < 3000  # nobody can write for minutes about a 16-line ticket
    assert Pipeline(settings, ScriptedProvider({})).compact is False

    long = make_settings(ollama_compact=False)
    assert Pipeline(long, OllamaProvider(long, client)).compact is False


# -- mistakes that the sums settle without another reading -----------------------------------------


def test_swapped_columns_are_put_right_only_when_both_sums_prove_it():
    swapped = [
        "p1-l12 | FLETE AEREO PRIORITY | tax 271.50 | amount 48.87",
        "p1-l13 | AIRPORT FEE | tax 30.25 | amount 0.00",
    ]
    a = judge(reply(items=swapped))
    assert [(i.tax, i.amount) for i in a.line_items] == [("48.87", "271.50"), ("0.00", "30.25")]
    assert a.decision.status == "auto_approved"
    one = [swapped[0], ITEMS[1]]
    assert judge(reply(items=one)).decision.status == "needs_review"


def test_a_heading_with_a_borrowed_amount_is_dropped_only_when_the_rest_adds_up():
    heading = "p1-l11 | CEMIA001000001 - LBS 3.40 | amount 271.50"
    a = judge(reply(items=[heading, *ITEMS]))
    assert len(a.line_items) == 2 and a.decision.status == "auto_approved"
    assert judge(reply(items=[heading, ITEMS[0]])).decision.status == "needs_review"


# -- names and numbers that are printed, but are something else --------------------------------------


def test_another_code_is_not_the_invoice_number():
    """A ticket without a number: the model offers the customer's code. It used to be approved."""
    rows = [r if "FACTURA" not in r else "TERMINO  CONTADO" for r in ROWS]
    a = judge(reply(invoice_number="invoice_number | p1-l3 | h | CE-000123"), rows)
    assert a.decision.status == "needs_review"
    assert "another code" in a.fields["invoice_number"].issues[-1]


@pytest.mark.parametrize("above", ["Invoice #", "FACTURA", "Número", "Invoice  Date  Terms"])
def test_a_number_under_its_label_is_fine(above):
    rows = [*ROWS[:5], above, "FTBVI-000555", *ROWS[6:]]
    a = judge(reply(invoice_number="invoice_number | p1-l7 | h | FTBVI-000555"), rows)
    assert a.fields["invoice_number"].confidence == 1


def test_the_branch_is_not_the_customer():
    rows = [ROWS[0], "PIANTINI", *ROWS[1:3], ROWS[3], *ROWS[4:]]
    branch = reply(customer_name="customer_name | p1-l2 | h | PIANTINI")
    assert judge(branch, rows).fields["customer_name"].confidence < 0.85
    joined = judge(reply(customer_name="customer_name | p1-l5 | h | PIANTINI / ANA LUCIA REYES SANTANA"), rows)
    assert joined.decision.status == "needs_review"
    labelled = [ROWS[0], "Bill to: PIANTINI", *ROWS[1:]]
    assert judge(branch, labelled).fields["customer_name"].confidence == 1


# -- when a second reading is worth its time ----------------------------------------------------------


def second_look(data: dict, rows=ROWS, conf=None) -> bool:
    doc = doc_from_rows(rows, conf=conf)
    return worth_a_second_look(LLMExtraction.model_validate(expand(data)), doc, make_settings())


def test_no_second_reading_when_the_mistake_is_on_the_paper():
    rows = [r.replace("350.62", "450.62") for r in ROWS]
    wrong_total = reply(total="total | p1-l16 | h | RD$450.62")
    assert judge(wrong_total, rows).decision.status == "needs_review"
    assert not second_look(wrong_total, rows)


def test_no_second_reading_when_the_scan_is_the_problem():
    assert judge(reply(), conf=62).decision.status == "needs_review"
    assert not second_look(reply(), conf=62)
    assert not second_look(reply(total="total | p1-l16 | m | RD$350.62"), conf=62)


@pytest.mark.parametrize(
    "answer",
    [
        reply(items=ITEMS[:1]),  # a printed row was skipped
        reply(total=""),  # a required value is missing
        reply(total="total | p1-l16 | h | RD$999.99"),  # a value that is not printed
        reply(invoice_number="invoice_number | p1-l6 | l | FTBVI-000555"),  # the only problem is the model's doubt
    ],
)
def test_a_second_reading_when_it_can_help(answer):
    assert judge(answer).decision.status == "needs_review"
    assert second_look(answer)


def test_no_second_reading_for_a_letter():
    letter = ["Dear customer,", "our office moves on 3 March.", "Thank you"]
    nothing = {"document_type": "other", "fields": [], "line_items": []}
    assert not second_look(nothing, letter)
    assert second_look(nothing)  # amounts are printed: "other" may be the mistake
