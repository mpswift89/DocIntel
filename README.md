# docintel

A production-style **Document Intelligence & Extraction Pipeline** for invoices and receipts.

- **Digital vs. scanned routing** per page (text layer quality, image coverage, garbled fonts)
- **OpenCV + Tesseract**: blur detection, denoising, background/contrast cleanup, 0/90/180/270
  orientation, deskew, sharpening, low-confidence line re-reads, boxes mapped back to the page
- **Structured LLM output** (one JSON schema for every provider) with **grounding citations**:
  each value is checked against the line where it is printed, with a bounding box
- **Deterministic math verification** (`Decimal`): line extensions, items → subtotal, tax rate,
  total reconciliation, date order
- **Confidence-based routing**: `auto_approved` vs. `needs_review`, with hard/soft reasons and
  escalation to a stronger tier
- **FastAPI service** (sync + async jobs + a human review queue), **CLI**, **synthetic messy PDFs**,
  **automated evaluation with safety gates**, and **pytest + GitHub Actions CI**

Providers behind one interface. Switching is a single environment variable:

| `DOCINTEL_LLM_PROVIDER` | Fast tier | Escalation | Cost |
|---|---|---|---|
| `ollama` (default) | local `qwen4`, no thinking | `qwen4`, thinking `medium` | $0, offline |
| `anthropic` | `claude-haiku-5-5` (effort low) | `claude-sonnet-5-5` (effort medium, server-side refusal fallback) | ~$0.0005/doc fast tier |
| `rules` | regex baseline | none | $0 (CI) |

## Quick start

```bash
brew install tesseract
uv sync
uv run docintel doctor
uv run docintel synth                                    # 29 synthetic messy PDFs
uv run docintel extract data/synthetic/scan_classic_rot90.pdf
uv run docintel eval --gate                              # evaluation + safety gates
uv run pytest
uv run docintel serve                                    # http://127.0.0.1:8000/docs
```

Claude: run `ant auth login` (or set `ANTHROPIC_API_KEY`), then
`uv run docintel --provider anthropic extract file.pdf`.

## Results (29 synthetic documents, M4 Max)

| | ollama qwen4 | rules baseline |
|---|---|---|
| Wrong documents auto-approved | **0** | **0** |
| Defective documents sent to review | **4/4** | **4/4** |
| Field accuracy | 1.000 | 0.973 |
| Straight-through rate (clean docs) | 0.96 | 0.68 |
| Latency p50 | 10.7 s | 0.95 s |

These are synthetic documents. Confirm the thresholds on labelled real documents before
production (see the tutorial, §20.4).

## Documentation

**[docs/TUTORIAL.md](docs/TUTORIAL.md)** is the full developer tutorial: architecture, every
stage and why it works the way it does, the providers, API, evaluation and CI, and recipes
for adding fields, math rules, providers, languages, and for tuning thresholds.
