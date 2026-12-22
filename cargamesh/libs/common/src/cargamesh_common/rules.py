"""Loaders for versioned seed configuration (tariff rules, tenants, rate cards)."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from .domain import RateCard, TariffRuleSet, Tenant
from .settings import get_settings


def _seed(name: str) -> Path:
    return get_settings().seed_dir / name


@lru_cache
def load_tariff_rules(path: str | None = None) -> TariffRuleSet:
    return TariffRuleSet.model_validate_json(Path(path or _seed("tariff_rules.json")).read_text("utf-8"))


def _tenant_packs() -> list[dict]:
    """Onboarded tenants: data/tenants/<id>/tenant.json = {"tenant": {...}, "rate_card": {...}}.
    This is what the Backstage "Onboard Courier Tenant" template opens a pull request for."""
    root = get_settings().data_dir / "tenants"
    return [json.loads(p.read_text("utf-8")) for p in sorted(root.glob("*/tenant.json"))] if root.is_dir() else []


def _demo(name: str) -> list[dict]:
    """The three demo couriers exist only on a developer's machine. Real installations use data/tenants/ packs."""
    return json.loads(_seed(name).read_text("utf-8")) if get_settings().app_env == "local" else []


@lru_cache
def load_tenants() -> list[Tenant]:
    rows = _demo("tenants.json") + [p["tenant"] for p in _tenant_packs()]
    tenants = {t["id"]: Tenant.model_validate(t) for t in rows}
    prefixes = [t.casillero_prefix for t in tenants.values()]
    if len(prefixes) != len(set(prefixes)):
        raise ValueError(f"casillero prefixes must be unique across tenants: {prefixes}")
    return list(tenants.values())


@lru_cache
def load_rate_cards() -> dict[str, RateCard]:
    rows = _demo("rate_cards.json") + [p["rate_card"] for p in _tenant_packs()]
    cards = [RateCard.model_validate(c) for c in rows]
    return {c.tenant_id: c for c in cards}
