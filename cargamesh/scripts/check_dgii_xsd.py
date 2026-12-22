"""Compare the vendored DGII schemas (crm_api/dgii/xsd) with files you downloaded from dgii.gov.do in a browser.

    uv run python scripts/check_dgii_xsd.py ~/Downloads/xsd

DGII's site refuses automated downloads, so this step stays manual. Whitespace and comments are ignored. Exit code 1
means at least one schema differs: read the difference, copy the new file over the old one, and run the CRM tests.
"""

from __future__ import annotations

import sys
from pathlib import Path

from lxml import etree

VENDORED = Path(__file__).resolve().parents[1] / "services/crm-api/src/crm_api/dgii/xsd"


def canonical(path: Path) -> bytes:
    parser = etree.XMLParser(remove_comments=True, remove_blank_text=True, resolve_entities=False, no_network=True)
    return etree.tostring(etree.fromstring(path.read_bytes(), parser), method="c14n")


def key(name: str) -> str:
    return "".join(ch for ch in name.lower() if ch.isalnum()).removesuffix("xsd").replace("v10", "")


def main() -> int:
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_dir():
        print(__doc__)
        return 2
    fresh = {key(p.name): p for p in Path(sys.argv[1]).rglob("*.xsd")}
    different = 0
    for ours in sorted(VENDORED.glob("*.xsd")):
        theirs = fresh.get(key(ours.name))
        state = "not in the folder" if theirs is None else "same" if canonical(ours) == canonical(theirs) else "DIFFERENT"
        different += state == "DIFFERENT"
        print(f"{state:18} {ours.name}")
    return 1 if different or not fresh else 0


if __name__ == "__main__":
    raise SystemExit(main())
