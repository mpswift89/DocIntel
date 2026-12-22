"""The LLM output contract: a JSON schema plus lenient Pydantic models to read it.

Design constraints (the same schema goes to Ollama's grammar and Claude's structured
outputs):
  * No unions or nullable types: every field object has ``found: bool`` plus a
    string ``value``. Claude allows only 16 union-typed parameters per request; this
    schema has none.
  * Every property is required, with ``additionalProperties: false`` everywhere. Claude
    writes properties in schema order and cannot go back to an optional one it skipped.
  * Values are strings copied as printed; typed parsing is deterministic code
    (normalize.py), which keeps the model from "helpfully" reformatting numbers.
  * Inside each field, ``line_ids`` comes BEFORE ``value``: the model commits to where
    the value is printed before it writes the value (cite, then copy).
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from docintel.fields import FIELD_NAMES, FIELD_SPECS, FieldSpec

DOCUMENT_TYPES = ("invoice", "receipt", "other")
CONFIDENCE_LEVELS = ("high", "medium", "low")

_LINE_IDS = {
    "type": "array",
    "items": {"type": "string"},
    "description": 'Ids of the line(s) where the value is printed, e.g. ["p1-l7"]. Empty if not found.',
}


def _field_schema(spec: FieldSpec) -> dict:
    return {
        "type": "object",
        "description": spec.description,
        "properties": {
            "found": {"type": "boolean", "description": "True only if the value is printed in the document."},
            "line_ids": _LINE_IDS,
            "value": {"type": "string", "description": 'The value exactly as printed; "" if not found.'},
            "confidence": {"type": "string", "enum": list(CONFIDENCE_LEVELS)},
        },
        "required": ["found", "line_ids", "value", "confidence"],
        "additionalProperties": False,
    }


def extraction_schema() -> dict:
    item_props = {
        "line_ids": _LINE_IDS,
        "description": {"type": "string"},
        "quantity": {"type": "string", "description": 'As printed, "" if the row has no quantity.'},
        "unit_price": {"type": "string", "description": 'As printed, "" if the row has no unit price.'},
        "tax": {
            "type": "string",
            "description": 'Tax amount of the row when it has its own column (ITBIS, IVA, VAT), else "".',
        },
        "amount": {"type": "string", "description": "The row's extended amount as printed."},
    }
    return {
        "type": "object",
        "properties": {
            "document_type": {"type": "string", "enum": list(DOCUMENT_TYPES)},
            "fields": {
                "type": "object",
                "properties": {spec.name: _field_schema(spec) for spec in FIELD_SPECS},
                "required": list(FIELD_NAMES),
                "additionalProperties": False,
            },
            "line_items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": item_props,
                    "required": list(item_props),
                    "additionalProperties": False,
                },
            },
            "notes": {"type": "string", "description": 'Short note on anything ambiguous, or "".'},
        },
        "required": ["document_type", "fields", "line_items", "notes"],
        "additionalProperties": False,
    }


# ---------------------------------------------------------------------------------
# Lenient readers. Constrained decoding should make these strict anyway, but a model
# server bug must degrade into "needs review", never into a crash.
# ---------------------------------------------------------------------------------


def _as_str(v) -> str:
    return "" if v is None else str(v).strip()


def _as_ids(v) -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        v = [v]
    return [str(x).strip() for x in v if str(x).strip()]


class LLMField(BaseModel):
    model_config = ConfigDict(extra="ignore")
    found: bool = False
    line_ids: list[str] = Field(default_factory=list)
    value: str = ""
    confidence: str = "medium"

    clean_value = field_validator("value", mode="before")(_as_str)
    clean_ids = field_validator("line_ids", mode="before")(_as_ids)

    @field_validator("confidence", mode="before")
    @classmethod
    def _conf(cls, v) -> str:
        v = _as_str(v).lower()
        return v if v in CONFIDENCE_LEVELS else "medium"

    @model_validator(mode="after")
    def _consistent(self) -> LLMField:
        if self.found and not self.value:
            self.found = False  # "found" with nothing to show is not found
        return self


class LLMLineItem(BaseModel):
    model_config = ConfigDict(extra="ignore")
    line_ids: list[str] = Field(default_factory=list)
    description: str = ""
    quantity: str = ""
    unit_price: str = ""
    tax: str = ""
    amount: str = ""

    clean_strs = field_validator("description", "quantity", "unit_price", "tax", "amount", mode="before")(_as_str)
    clean_ids = field_validator("line_ids", mode="before")(_as_ids)


class LLMExtraction(BaseModel):
    model_config = ConfigDict(extra="ignore")
    document_type: str = "other"
    fields: dict[str, LLMField] = Field(default_factory=dict)
    line_items: list[LLMLineItem] = Field(default_factory=list)
    notes: str = ""

    clean_notes = field_validator("notes", mode="before")(_as_str)

    @field_validator("document_type", mode="before")
    @classmethod
    def _doc_type(cls, v) -> str:
        v = _as_str(v).lower()
        return v if v in DOCUMENT_TYPES else "other"

    @model_validator(mode="after")
    def _all_fields(self) -> LLMExtraction:
        for name in FIELD_NAMES:
            self.fields.setdefault(name, LLMField())
        self.fields = {k: v for k, v in self.fields.items() if k in FIELD_NAMES}
        self.line_items = [i for i in self.line_items if i.description or i.amount]
        return self
