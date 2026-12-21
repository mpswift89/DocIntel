from datetime import date
from decimal import Decimal

import pytest

from docintel.extract.normalize import (
    find_currencies,
    find_dates,
    find_numbers,
    fix_ocr_digits,
    infer_decimal_separator,
    money_str,
    norm_text,
    normalize_currency,
    number_str,
    parse_amount,
    parse_date,
    parse_percent,
)


@pytest.mark.parametrize(
    ("text", "hint", "expected"),
    [
        ("$1,234.50", ".", "1234.50"),
        ("1.234,50 EUR", ",", "1234.50"),
        ("RD$ 3,540.00", ".", "3540.00"),
        ("(12.00)", ".", "-12.00"),
        ("-$393.25", ".", "-393.25"),
        ("12.00-", ".", "-12.00"),
        ("1'234.50", ".", "1234.50"),
        ("1 234,56", ",", "1234.56"),
        ("1,234", ".", "1234"),  # ambiguous: hint "." => comma is thousands
        ("1.234", ",", "1234"),  # ambiguous: hint "," => dot is thousands
        ("1.234", ".", "1.234"),
        ("7,5", ".", "7.5"),  # one comma, one decimal digit => decimal comma
        ("1,000,000", ".", "1000000"),
        ("1,2O4.0O", ".", "1204.00"),  # OCR confusions
        ("USD 99", ".", "99"),
    ],
)
def test_parse_amount(text, hint, expected):
    assert parse_amount(text, hint) == Decimal(expected)


@pytest.mark.parametrize("text", ["", "   ", "N/A", "Total", None])
def test_parse_amount_rejects_non_numbers(text):
    assert parse_amount(text) is None


def test_parse_percent_and_canonical_strings():
    assert parse_percent("8.25%") == Decimal("8.25")
    assert parse_percent("21 %") == Decimal("21")
    assert number_str(Decimal("21.000")) == "21"
    assert number_str(Decimal("3.50")) == "3.5"
    assert money_str(Decimal("5")) == "5.00"
    assert money_str(None) is None


def test_fix_ocr_digits_leaves_words_alone():
    assert fix_ocr_digits("INVOICE") == "INVOICE"
    assert fix_ocr_digits("1O0") == "100"


def test_find_numbers_offsets():
    text = "Copy paper  2  $45.00  $90.00"
    found = find_numbers(text)
    assert [v for _, _, v in found] == [Decimal("2"), Decimal("45.00"), Decimal("90.00")]
    s, e, _ = found[-1]
    assert text[s:e] == "90.00"


@pytest.mark.parametrize(
    ("text", "order", "expected"),
    [
        ("03/15/2026", "MDY", date(2026, 3, 15)),
        ("15/03/2026", "MDY", date(2026, 3, 15)),  # day > 12 disambiguates
        ("05/03/2026", "DMY", date(2026, 3, 5)),
        ("05/03/2026", "MDY", date(2026, 5, 3)),
        ("2026-10-26 14:32", "MDY", date(2026, 10, 26)),
        ("March 15, 2026", "MDY", date(2026, 3, 15)),
        ("15 Mar 2026", "MDY", date(2026, 3, 15)),
        ("15 de marzo de 2026", "MDY", date(2026, 3, 15)),
        ("Issued 23 Apr 2026", "MDY", date(2026, 4, 23)),
        ("05-Jan-26", "MDY", date(2026, 1, 5)),
    ],
)
def test_parse_date(text, order, expected):
    assert parse_date(text, order) == expected


def test_parse_date_rejects_impossible_dates():
    assert parse_date("02/31/2026") is None
    assert parse_date("no date here") is None


def test_find_dates_does_not_double_count():
    found = find_dates("Invoice Date: 03/15/2026  Due Date: 04/14/2026")
    assert [d for _, _, d in found] == [date(2026, 3, 15), date(2026, 4, 14)]


def test_currency():
    assert normalize_currency("RD$") == "DOP"
    assert normalize_currency("$") == "USD"
    assert normalize_currency("$", dollar_currency="CAD") == "CAD"
    assert normalize_currency("EUR") == "EUR"
    assert normalize_currency("€") == "EUR"
    assert normalize_currency("euros") == "EUR"
    assert normalize_currency("nothing") is None
    codes = [c for _, _, c in find_currencies("TOTAL  RD$ 580.56  (USD 9.70)")]
    assert codes == ["DOP", "USD"]


def test_decimal_separator_inference():
    assert infer_decimal_separator(["Subtotal 1.172,00 EUR", "VAT 246,12 EUR"]) == ","
    assert infer_decimal_separator(["Subtotal $1,172.00", "Tax $96.69"]) == "."


def test_norm_text():
    assert norm_text("  Harbor &  Pine, Hardware. ") == "harbor & pine hardware"
    assert norm_text("INV—2026") == norm_text("inv 2026")
