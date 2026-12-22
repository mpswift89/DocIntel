"""The orchestrator: bytes in, ExtractionResult out.

    load -> route + read (digital text | preprocess + OCR)
         -> fast tier extraction -> assess (ground, verify, score, decide)
         -> if needs_review for a reason a better model can fix: strong tier with feedback
         -> result (+ every attempt's model, tokens, cost and latency for audit)

Infrastructure failures (model server down, credentials missing) raise
LLMUnavailableError so callers can retry later. A bad model answer becomes a
needs_review result; it never crashes the request.
"""

from __future__ import annotations

import logging
from time import perf_counter

from pydantic import ValidationError

from docintel import PIPELINE_VERSION
from docintel.assessment import Assessment, assess, feedback_for, worth_a_second_look
from docintel.config import Settings, get_settings
from docintel.errors import LLMError, LLMUnavailableError
from docintel.extract import compact
from docintel.extract.prompts import build_system_prompt, build_user_prompt
from docintel.extract.schema import LLMExtraction, extraction_schema
from docintel.fields import FIELD_SPECS
from docintel.ingest import load_document, read_document
from docintel.llm import LLMProvider, LLMRequest, Tier, create_provider
from docintel.models import (
    Attempt,
    Decision,
    DocumentText,
    ExtractedField,
    ExtractionResult,
    GroundingStatus,
    Reason,
)
from docintel.routing.confidence import should_escalate

log = logging.getLogger("docintel.pipeline")


class Pipeline:
    def __init__(self, settings: Settings | None = None, provider: LLMProvider | None = None):
        self.settings = settings or get_settings()
        self.provider = provider or create_provider(self.settings)
        self.compact = self.provider.compact_output
        self.system_prompt = build_system_prompt() + (compact.INSTRUCTIONS if self.compact else "")
        self.schema = compact.compact_schema() if self.compact else extraction_schema()

    # -- public ---------------------------------------------------------------------------

    def read(self, data: bytes) -> tuple[str, DocumentText]:
        """Ingest only (routing, preprocessing, OCR). Returns (sha256, document text)."""
        loaded = load_document(data, self.settings)
        try:
            return loaded.sha256, read_document(loaded, self.settings)
        finally:
            loaded.close()

    def process(self, data: bytes, filename: str = "document") -> ExtractionResult:
        started = perf_counter()
        timings: dict[str, float] = {}
        sha, doc = self.read(data)
        timings["ingest_s"] = round(perf_counter() - started, 3)

        attempts: list[Attempt] = []
        assessment: Assessment | None = None
        if doc.lines:
            t = perf_counter()
            assessment = self._attempt(doc, Tier.FAST, None, attempts)
            if self._should_escalate(assessment, doc):
                feedback = (
                    feedback_for(assessment)
                    if assessment
                    else ["The previous attempt did not return valid structured output."]
                )
                strong = self._attempt(doc, Tier.STRONG, feedback, attempts)
                if strong is not None:
                    assessment = strong
            timings["extract_verify_s"] = round(perf_counter() - t, 3)

        result = self._result(sha, filename, doc, assessment, attempts, timings)
        result.timings_s["total_s"] = round(perf_counter() - started, 3)
        log.info(
            "document processed",
            extra={
                "document_id": sha[:16],
                "pages": len(doc.pages),
                "kind": doc.kind,
                "decision": result.decision.status,
                "confidence": result.decision.confidence,
                "reasons": [r.code for r in result.decision.reasons if r.severity == "hard"],
                "attempts": [f"{a.tier}:{a.model}:{a.status}" for a in attempts],
                "cost_usd": result.total_cost_usd,
                "total_s": result.timings_s["total_s"],
            },
        )
        return result

    # -- internals --------------------------------------------------------------------

    def _should_escalate(self, assessment: Assessment | None, doc: DocumentText) -> bool:
        if not (self.settings.escalation_enabled and self.provider.supports_escalation):
            return False
        if assessment is None:
            return True
        if assessment.raw is None or not should_escalate(assessment.decision, assessment.fields):
            return False
        return worth_a_second_look(assessment.raw, doc, self.settings)

    def _token_limit(self, doc: DocumentText, tier: Tier) -> int:
        """Room for the answer, which grows with the document, and for the thinking of the strong tier.

        Without it, a local model can think in circles for minutes about a line that the scan destroyed.
        """
        per_line = 40 if self.compact else 120
        return 1000 + per_line * len(doc.lines) + (self.settings.ollama_think_tokens if tier is Tier.STRONG else 0)

    def _attempt(
        self, doc: DocumentText, tier: Tier, feedback: list[str] | None, attempts: list[Attempt]
    ) -> Assessment | None:
        request = LLMRequest(
            system=self.system_prompt,
            user=build_user_prompt(doc, feedback),
            schema=self.schema,
            tier=tier,
            document=doc,
            max_output_tokens=self._token_limit(doc, tier),
        )
        t = perf_counter()
        try:
            response = self.provider.complete_json(request)
            raw = LLMExtraction.model_validate(compact.expand(response.data) if self.compact else response.data)
        except LLMUnavailableError:
            raise
        except (LLMError, ValidationError) as exc:
            message = exc.message if isinstance(exc, LLMError) else f"schema validation failed: {exc}"
            attempts.append(
                Attempt(
                    tier=tier,
                    provider=self.provider.name,
                    model=self.provider.model_for(tier),
                    latency_s=round(perf_counter() - t, 3),
                    status="error",
                    error=message[:500],
                )
            )
            log.warning("extraction attempt failed", extra={"tier": str(tier), "error": message[:200]})
            return None

        assessment = assess(raw, doc, self.settings)
        attempts.append(
            Attempt(
                tier=tier,
                provider=response.provider,
                model=response.model,
                latency_s=response.latency_s,
                input_tokens=response.input_tokens,
                output_tokens=response.output_tokens,
                cost_usd=response.cost_usd,
                status=assessment.decision.status,
                confidence=assessment.decision.confidence,
                reason_codes=sorted({r.code for r in assessment.decision.reasons}),
            )
        )
        return assessment

    def _result(
        self,
        sha: str,
        filename: str,
        doc: DocumentText,
        assessment: Assessment | None,
        attempts: list[Attempt],
        timings: dict[str, float],
    ) -> ExtractionResult:
        threshold = self.settings.auto_approve_threshold
        if assessment is None:
            if not doc.lines:
                reason = Reason(code="no_text", message="no text could be read from the document", severity="hard")
            else:
                errors = "; ".join(a.error or "" for a in attempts if a.error)
                reason = Reason(code="extraction_failed", message=f"no valid extraction: {errors}", severity="hard")
            fields = {
                s.name: ExtractedField(name=s.name, kind=s.kind, found=False, grounding=GroundingStatus.MISSING)
                for s in FIELD_SPECS
            }
            return ExtractionResult(
                document_id=sha,
                filename=filename,
                pipeline_version=PIPELINE_VERSION,
                document_kind=doc.kind,
                fields=fields,
                decision=Decision(status="needs_review", confidence=0.0, threshold=threshold, reasons=[reason]),
                pages=doc.pages,
                attempts=attempts,
                timings_s=timings,
                total_cost_usd=round(sum(a.cost_usd for a in attempts), 6),
            )
        return ExtractionResult(
            document_id=sha,
            filename=filename,
            pipeline_version=PIPELINE_VERSION,
            document_type=assessment.document_type,
            document_kind=doc.kind,
            fields=assessment.fields,
            line_items=assessment.line_items,
            math_checks=assessment.math_checks,
            decision=assessment.decision,
            pages=doc.pages,
            attempts=attempts,
            timings_s=timings,
            total_cost_usd=round(sum(a.cost_usd for a in attempts), 6),
            model_notes=assessment.notes,
        )
