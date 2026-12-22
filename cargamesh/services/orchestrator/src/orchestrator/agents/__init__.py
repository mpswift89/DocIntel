from __future__ import annotations

from ..engine.graph import Agent
from .commit import CrmCommitAgent, HoldAgent, NotifyClientAgent
from .compliance import ComplianceAgent
from .intake import IntakeAgent, PrealertMatchAgent
from .invoice import InvoiceVerificationAgent
from .review import ReviewGateAgent
from .tariff import TariffClassificationAgent
from .valuation import BillingQuoteAgent, ValuationAgent


def build_agents(signing_key: str) -> dict[str, Agent]:
    agents: list[Agent] = [
        IntakeAgent(), PrealertMatchAgent(), InvoiceVerificationAgent(), TariffClassificationAgent(),
        ComplianceAgent(), ValuationAgent(), BillingQuoteAgent(), ReviewGateAgent(signing_key),
        CrmCommitAgent(), NotifyClientAgent(), HoldAgent(),
    ]
    return {a.name: a for a in agents}
