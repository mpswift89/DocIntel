"""Prompts. The system prompt is static (cacheable); the document goes in the user turn.

The field list is generated from fields.FIELD_SPECS, so the prompt, the schema and
the verifier never drift apart.
"""

from __future__ import annotations

from docintel.fields import FIELD_SPECS
from docintel.models import DocumentText

_SYSTEM_TEMPLATE = """\
You extract structured data from business documents (invoices and receipts) for an \
accounts-payable system. Automated checks will verify every value you return against \
the source text and recompute the arithmetic, so accuracy and traceability matter more \
than completeness.

The document is given as numbered lines. Each line starts with an id in brackets, such \
as [p1-l7] for page 1, line 7. Wide gaps between columns are shown as two spaces. \
Text on scanned pages comes from OCR and can contain recognition errors (for example \
O for 0, l for 1, or missing spaces).

For each field:
- found: true only if the value is printed in the document.
- line_ids: the id(s) of the line(s) where the value itself is printed (not just its label).
- value: the value copied as printed, including currency symbols and separators \
(for example "$1,234.50", "1.234,50 EUR", "03/15/2026", "15 Mar 2026"). Do not \
reformat, convert or compute it. If OCR clearly garbled a character, correct only \
that character.
- confidence: high, medium or low: how sure you are that the value is correct and \
belongs to this field.
- If the value is not printed: found false, value "", line_ids [], confidence high.

Never calculate a value that is not printed (for example a missing total or tax). \
Never fix the document's own arithmetic: if the printed numbers do not add up, report \
them exactly as printed; the checks will send the document to a person.

Fields:
{fields}

line_items: one entry per purchased product or service row, in document order, \
including rows that continue on later pages. Copy description, quantity, unit_price, \
tax and amount as printed, using "" for a column the row does not have. A column headed \
TAX, IVA or ITBIS holds the tax of the row: copy it to tax, never to unit_price. \
A letter after an amount (E for exempt) is not part of it. Every line item has an amount. \
A heading without one is not a line item, and the priced rows under it are: courier \
tickets print a package ("ABMIA001234567 - LBS 3.40", then "ARTICULO PERSONAL") above its \
charges (FLETE AEREO, COMBUSTIBLE, TASA DGA...). Return each charge of every package, and \
no package rows. Subtotal, \
discount, shipping, tax and total rows are not line items. Cite each row's line id.

document_type: "invoice", "receipt", or "other" when the document is neither \
(for example a letter, memo, statement or quote).
notes: a short note about anything ambiguous, or "".
"""


def build_system_prompt() -> str:
    fields = "\n".join(f"- {s.name}: {s.description}" for s in FIELD_SPECS)
    return _SYSTEM_TEMPLATE.format(fields=fields)


def render_document(doc: DocumentText) -> str:
    by_page: dict[int, list[str]] = {}
    for line in doc.lines:
        note = f"  (OCR confidence {line.conf:.0f}%)" if line.conf is not None and line.conf < 70 else ""
        by_page.setdefault(line.page, []).append(f"[{line.id}] {line.text}{note}")
    parts: list[str] = []
    for page in doc.pages:
        if page.route == "digital":
            source = "digital text layer"
        else:
            q = page.quality
            conf = f", mean OCR confidence {q.ocr_mean_conf:.0f}%" if q and q.ocr_mean_conf is not None else ""
            source = f"scanned, OCR{conf}"
        parts.append(f"--- page {page.number} ({source}) ---")
        parts.extend(by_page.get(page.number, ["(no text found on this page)"]))
    return "\n".join(parts)


def build_user_prompt(doc: DocumentText, feedback: list[str] | None = None) -> str:
    prompt = (
        f"Extract the fields from this {len(doc.pages)}-page document.\n\n"
        f"<document>\n{render_document(doc)}\n</document>"
    )
    if feedback:
        issues = "\n".join(f"- {item}" for item in feedback)
        prompt += (
            "\n\nA previous extraction of this document was flagged by the automated checks:\n"
            f"{issues}\n"
            "Re-read the relevant lines carefully and extract again. Report values exactly as "
            "printed, even if the document's own arithmetic is inconsistent."
        )
    return prompt
