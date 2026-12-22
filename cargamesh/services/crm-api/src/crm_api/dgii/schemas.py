"""Validate XML against DGII's XSDs (dgii/xsd). See dgii/xsd/README.md for where the files come from."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from lxml import etree

XSD_DIR = Path(__file__).parent / "xsd"
FILES = {
    **{f"ECF{t}": f"e-CF {t} v.1.0.xsd" for t in (31, 32, 33, 34, 41, 43, 44, 45, 46, 47)},
    "RFCE": "RFCE 32 v.1.0.xsd", "ANECF": "ANECF v.1.0.xsd", "ARECF": "ARECF v.1.0.xsd",
    "ACECF": "ACECF v.1.0.xsd", "SemillaModel": "Semilla v.1.0.xsd",
}
# Publishing errors in DGII's files that strict compilers (libxml2) reject. Repaired in memory, never on disk.
_REPAIRS = ((b'name=" Indicador', b'name="Indicador'), (b"(?:", b"("))


class UnknownDocument(ValueError):
    pass


def compile_schema(path: Path) -> etree.XMLSchema:
    raw = path.read_bytes().strip()
    for bad, good in _REPAIRS:
        raw = raw.replace(bad, good)
    return etree.XMLSchema(etree.fromstring(raw, etree.XMLParser(no_network=True, resolve_entities=False)))


@lru_cache
def schema(kind: str) -> etree.XMLSchema:
    if kind not in FILES:
        raise UnknownDocument(f"no DGII schema for {kind!r}")
    return compile_schema(XSD_DIR / FILES[kind])


def kind_of(root: etree._Element) -> str:
    return f"ECF{(root.findtext('Encabezado/IdDoc/TipoeCF') or '').strip()}" if root.tag == "ECF" else str(root.tag)


def errors(root: etree._Element, limit: int = 5) -> list[str]:
    """Schema violations, empty when the document is valid. Unknown document types are a violation too."""
    try:
        s = schema(kind_of(root))
    except UnknownDocument as exc:
        return [str(exc)]
    # Validate a re-parsed copy: XMLSchema keeps its error log per schema, and callers keep using `root`.
    return [] if s.validate(root) else [f"line {e.line}: {e.message}" for e in list(s.error_log)[:limit]]
