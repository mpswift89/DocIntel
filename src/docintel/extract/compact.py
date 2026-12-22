"""A short wire format for local models: the same answer in about a third of the tokens.

A local model spends 90% of its time writing, and most of the full schema is scaffolding ("found", "line_ids",
"confidence" for every field; seven keys for every line item). Here each field and each line item is one string, and
``expand`` turns the reply back into the full format, so grounding, checks and routing do not know the difference.

    field       "subtotal | p1-l14 | h | RD$302.40"
                name | line id(s) | confidence (h, m, l) | value as printed. A field that is not listed is not printed.
    line item   "p1-l12 | FLETE AEREO | tax 48.87 | amount 271.50"
                line id(s) | description | each printed column with its name. A column that is not printed is left out.

The model still commits to a line before it writes the value (cite, then copy).
"""

from __future__ import annotations

import re

from docintel.extract.schema import DOCUMENT_TYPES
from docintel.fields import FIELD_NAMES

_IDS = r"p\d+-l\d+(?:\s*,\s*p\d+-l\d+)*"
_IDS_RE = re.compile(rf"^\s*\[?(?P<ids>{_IDS})\]?\s*$")
_COLUMN_RE = re.compile(r"^(?P<name>quantity|unit_price|tax|amount)\b\s*[:=]?\s*(?P<value>.*)$", re.I | re.S)
_CONFIDENCE = {"h": "high", "m": "medium", "l": "low"}

INSTRUCTIONS = """

OUTPUT FORMAT. Write every field and every line item as one short string, with its parts separated by " | ":
- fields: name | line id | confidence | value. The confidence is h (high), m (medium) or l (low). \
List only the fields that are printed in the document, and leave the others out. A value comes from one place: never \
join texts from different lines. \
List tax_rate only if a percentage with its % sign is printed: an amount of tax is tax_amount. \
Example: "subtotal | p1-l14 | h | RD$1,302.40". \
Repair what the OCR clearly broke in a value, and nothing else: "03092026" after a date label is "03/09/2026", and \
"$3.233.26" is "$3,233.26".
- line_items: line id | description | then each number of the row after the name of its column: quantity, unit_price, \
tax or amount. Leave out the columns that the row does not have. One string per row. \
Examples: "p1-l12 | Copy paper | quantity 2 | unit_price $45.00 | amount $90.00" and \
"p1-l15 | FLETE AEREO | tax 48.87 | amount 271.50".
"""


def compact_schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "document_type": {"type": "string", "enum": list(DOCUMENT_TYPES)},
            "fields": {"type": "array", "items": {"type": "string"}},
            "line_items": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["document_type", "fields", "line_items"],
        "additionalProperties": False,
    }


def _ids(text: str) -> list[str]:
    return [i.strip() for i in text.split(",")]


NOT_FOUND = {"found": False, "line_ids": [], "value": "", "confidence": "high"}


def _fields(rows: list) -> dict[str, dict]:
    fields = {name: dict(NOT_FOUND) for name in FIELD_NAMES}
    for row in rows:
        name, _, rest = str(row).partition("|")
        name = name.strip().lower()
        if name not in fields or fields[name]["found"]:
            continue  # the first mention counts
        parts = [p.strip() for p in rest.split("|", 2)]
        if len(parts) == 3 and (m := _IDS_RE.match(parts[0])) and parts[1].lower() in _CONFIDENCE:
            ids, confidence, value = _ids(m["ids"]), _CONFIDENCE[parts[1].lower()], parts[2]
        else:
            # Not in the format: keep the value without its line. Grounding looks for it and trusts it less.
            ids, confidence, value = [], "low", parts[-1]
        if value:
            fields[name] = {"found": True, "line_ids": ids, "value": value, "confidence": confidence}
    return fields


def _item(text: str) -> dict:
    parts = [p.strip() for p in text.split("|")]
    item: dict = {"line_ids": [], "description": "", "quantity": "", "unit_price": "", "tax": "", "amount": ""}
    if m := _IDS_RE.match(parts[0]):
        item["line_ids"], parts = _ids(m["ids"]), parts[1:]
    words: list[str] = []
    for n, part in enumerate(parts):
        m = _COLUMN_RE.match(part) if n else None  # the first part is the description, whatever it says
        if m and not item[m["name"].lower()]:
            item[m["name"].lower()] = m["value"].strip()
        elif part:
            words.append(part)  # OCR noise may put a "|" inside a description. A lost number fails the sums.
    item["description"] = " ".join(words)
    return item


def expand(data: dict) -> dict:
    """The compact reply in the full format of ``extraction_schema()``."""
    fields = data.get("fields") if isinstance(data.get("fields"), list) else []
    items = data.get("line_items") if isinstance(data.get("line_items"), list) else []
    return {
        "document_type": data.get("document_type", "other"),
        "fields": _fields(fields),
        "line_items": [_item(str(i)) for i in items],
        "notes": "",
    }
