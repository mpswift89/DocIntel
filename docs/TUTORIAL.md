# docintel: developer tutorial

This guide explains how the Document Intelligence & Extraction Pipeline works: what each
stage does, why it was built that way, and how to change it safely. Read sections 1–3
first; after that each section stands alone, so use it as a reference.

**Contents**

1. [What the system does](#1-what-the-system-does)
2. [Quick start](#2-quick-start)
3. [Architecture and code map](#3-architecture-and-code-map)
4. [The result contract](#4-the-result-contract)
5. [Stage 1: loading and limits](#5-stage-1-loading-and-limits)
6. [Stage 2: digital vs. scanned routing](#6-stage-2-digital-vs-scanned-routing)
7. [Stage 3: image preprocessing (OpenCV)](#7-stage-3-image-preprocessing-opencv)
8. [Stage 4: OCR (Tesseract)](#8-stage-4-ocr-tesseract)
9. [Stage 5: line assembly and line ids](#9-stage-5-line-assembly-and-line-ids)
10. [Stage 6: structured LLM extraction](#10-stage-6-structured-llm-extraction)
11. [Stage 7: normalization](#11-stage-7-normalization)
12. [Stage 8: grounding citations](#12-stage-8-grounding-citations)
13. [Stage 9: deterministic math verification](#13-stage-9-deterministic-math-verification)
14. [Stage 10: confidence and routing](#14-stage-10-confidence-and-routing)
15. [Stage 11: escalation](#15-stage-11-escalation)
16. [LLM providers: Ollama, Claude, rules](#16-llm-providers-ollama-claude-rules)
17. [The HTTP API](#17-the-http-api)
18. [The CLI](#18-the-cli)
19. [Synthetic messy test PDFs](#19-synthetic-messy-test-pdfs)
20. [Evaluation](#20-evaluation)
21. [Tests and CI](#21-tests-and-ci)
22. [How to change things (recipes)](#22-how-to-change-things-recipes)
23. [Configuration reference](#23-configuration-reference)
24. [Operations, security and scaling](#24-operations-security-and-scaling)
25. [Troubleshooting](#25-troubleshooting)
26. [Design decisions and calibration notes](#26-design-decisions-and-calibration-notes)

---

## 1. What the system does

You upload an invoice or receipt (PDF, PNG, JPEG or TIFF). The system returns:

- **12 fields**: vendor, customer, invoice number, issue/due dates, currency, subtotal,
  discount, shipping, tax rate, tax amount, total. Each one is normalized (ISO dates, `1234.50`
  amounts, ISO 4217 currency codes).
- **Line items** (description, quantity, unit price, amount).
- **A grounding citation for every value**: the line ids, the text and the bounding box
  (in PDF points on the original page) where the value is printed.
- **Deterministic math checks**: line extensions, items to subtotal, tax to rate, total
  reconciliation, and due date not before the issue date.
- **A decision**: `auto_approved` or `needs_review`, with a confidence score and the reasons.

The model's only job is to read: find each value and say where it is. Everything that
decides whether a document can be trusted is deterministic code: parsing, grounding,
arithmetic, confidence and routing. That code can be unit-tested and audited, and it
gives the same answer for the same document every time.

**The core rule:** a wrong document must never be auto-approved. Straight-through rate
(how many documents skip human review) matters, but it comes second. The evaluation's
CI gate enforces both.

---

## 2. Quick start

Requirements: macOS or Linux, [uv](https://docs.astral.sh/uv/), Tesseract, and Ollama for
the default provider.

```bash
brew install tesseract          # Ubuntu: apt install tesseract-ocr tesseract-ocr-osd
cd docintel
uv sync                         # Python 3.13 venv + dependencies (pinned in uv.lock)

uv run docintel doctor          # checks Tesseract, the LLM provider and the data dir
uv run docintel synth           # writes 29 messy synthetic PDFs to data/synthetic/
uv run docintel extract data/synthetic/scan_classic_rot90.pdf
uv run docintel eval --gate     # full evaluation (local model, ~9 minutes)
uv run pytest                   # ~135 offline tests (~1 minute)
uv run docintel serve           # API on http://127.0.0.1:8000  (docs at /docs)
```

Switch providers with one variable:

```bash
DOCINTEL_LLM_PROVIDER=ollama     # default: local qwen4, offline, $0
DOCINTEL_LLM_PROVIDER=anthropic  # Claude Haiku 5.5 fast tier + Sonnet 5.5 escalation
DOCINTEL_LLM_PROVIDER=rules      # regex baseline, no model (CI)
```

or per command: `uv run docintel --provider rules extract file.pdf`.

---

## 3. Architecture and code map

```
 upload ──► load & sniff ──► per page: route ──┬─► digital: text-layer words ─────────────┐
 (PDF/PNG/  (ingest/loader)  (ingest/router)   │                                          │
  JPEG/TIFF)                                   └─► scanned: render 300 dpi gray           │
                                                    ─► OpenCV preprocess                  │
                                                       (blur score, denoise, background,  │
                                                        rotation, deskew, sharpen)        │
                                                    ─► Tesseract OCR + low-conf re-read   │
                                                    ─► boxes mapped back to page points ──┤
                                                                                          ▼
                                       line assembly: rows, column gaps, ids p{page}-l{n}
                                                                                          │
              ┌───────────────────────────────────────────────────────────────────────────┘
              ▼
  LLM (fast tier) ── JSON schema ──► lenient parse ──► normalize ──► ground ──► math/date checks
                                                                                        │
                                                    confidence ◄────────────────────────┘
                                                        │
                                                     decide ── auto_approved ──────────► result
                                                        │
                                                   needs_review
                                         and an escalatable reason?
                                                        │ yes
                                                        ▼
                             LLM (strong tier) with reviewer feedback ─► same checks ─► result
```

| Path | Responsibility |
|---|---|
| `src/docintel/config.py` | All settings (`DOCINTEL_*` env vars / `.env`) |
| `src/docintel/fields.py` | **The field catalogue**: one list drives the schema, prompt, normalizer, verifier and eval |
| `src/docintel/models.py` | Pydantic domain models; also the API response contract |
| `src/docintel/errors.py` | Typed errors with machine codes, HTTP statuses and hints |
| `ingest/loader.py` | Magic-byte sniffing, image→PDF, encryption/page/size limits |
| `ingest/router.py` | Per-page digital vs. scanned decision |
| `ingest/digital.py` | Words from the PDF text layer |
| `ingest/preprocess.py` | OpenCV: blur, noise, background, rotation, deskew, sharpening, coordinate transforms |
| `ingest/ocr.py` | Tesseract: orientation, OCR, low-confidence re-read, box mapping |
| `ingest/layout.py` | Words → lines with stable ids, column gaps, character spans |
| `ingest/__init__.py` | `read_document()`: orchestrates the above (OCR pages in parallel) |
| `extract/schema.py` | JSON schema for the model + lenient Pydantic parsing of its answer |
| `extract/prompts.py` | System prompt (static, cacheable) and the user prompt with numbered lines |
| `extract/normalize.py` | Money, percent, date and currency parsing (locale-aware) |
| `extract/grounding.py` | Finds each value in the cited lines (or elsewhere) and narrows the bbox |
| `verify/arithmetic.py` | Deterministic math and date checks with `Decimal` |
| `routing/confidence.py` | Field/document confidence, hard/soft reasons, decision, escalation rule |
| `assessment.py` | Pure function: model JSON + document → verified, scored, routed assessment |
| `pipeline.py` | Orchestration: read → fast attempt → maybe escalate → result + log line |
| `llm/` | `LLMProvider` interface, `ollama.py`, `anthropic.py`, `rules.py`, `factory.py` |
| `api/` | FastAPI app, SQLite job store, request/response schemas |
| `synth/` | Synthetic invoice generator and scan degradations |
| `evaluation.py` | Metrics, safety gates and Markdown/JSON reports |
| `cli.py` | `docintel extract | serve | synth | eval | doctor` |

Two design properties hold the system together:

1. **`assessment.assess()` is pure.** Given the document lines, the model's JSON and the
   settings, it always returns the same result. No I/O and no model calls. That is why
   most of the logic is tested without a model.
2. **`fields.FIELD_SPECS` is the single source of truth.** The JSON schema, the prompt's
   field list, normalization (by `kind`), grounding (by `kind`), the API's `/v1/info`, the
   review endpoint's validation and the evaluation all read it.

---

## 4. The result contract

`POST /v1/extract` and `docintel extract --json` return an `ExtractionResult`
(`models.py`). Abridged:

```json
{
  "document_id": "sha256 of the bytes",
  "document_type": "invoice",
  "document_kind": "scanned",
  "fields": {
    "total": {
      "found": true,
      "raw_value": "$4,849.70",
      "value": "4849.70",
      "kind": "money",
      "grounding": "exact",
      "citation": {"line_ids": ["p1-l18"], "page": 1, "text": "Total Due  $4,849.70",
                   "bbox": {"x0": 511.7, "y0": 415.2, "x1": 555.6, "y1": 424.6}},
      "model_confidence": "high",
      "confidence": 1.0,
      "issues": []
    }
  },
  "line_items": [{"index": 1, "description": "...", "quantity": "2", "unit_price": "45.00",
                  "amount": "90.00", "grounding": "exact", "citation": {}, "confidence": 1.0}],
  "math_checks": [{"name": "total_reconciles", "status": "pass", "expected": "4849.70",
                   "actual": "4849.70", "message": "..."}],
  "decision": {"status": "auto_approved", "confidence": 0.93, "threshold": 0.85, "reasons": []},
  "pages": [{"number": 1, "route": "scanned", "route_reason": "image covers 100% ...",
             "quality": {"blur_score": 1160.5, "rotation_deg": 90, "skew_deg": -1.5,
                         "ocr_mean_conf": 95.3, "steps": ["denoised(sigma=1.2,h=8)", "background_normalized", "rotated_90_cw", "..."]}}],
  "attempts": [{"tier": "fast", "provider": "ollama", "model": "qwen4", "latency_s": 9.3,
                "input_tokens": 1080, "output_tokens": 832, "cost_usd": 0.0,
                "status": "auto_approved"}],
  "timings_s": {"ingest_s": 1.17, "extract_verify_s": 9.33, "total_s": 10.5},
  "total_cost_usd": 0.0
}
```

Conventions:

- **Values are strings.** Money is `"1234.50"` (2 decimals, `Decimal` precision), percent is
  `"8.25"`, dates are `"YYYY-MM-DD"`, currency is ISO 4217. Strings avoid float rounding in
  JSON clients.
- **`raw_value` is what the model copied from the page.** `value` is the normalized form.
- **Bounding boxes are in PDF points (1/72 inch) of the original page, origin top-left**,
  even for rotated or skewed scans (see §7.6). A review UI can draw them directly.
- **`grounding`** is `exact | fuzzy | relocated | ungrounded | missing` (§12).
- **`decision.reasons`** have a machine `code`, a `severity` (`hard` blocks approval,
  `soft` explains a lower score) and the `field` involved.

**Changing the contract.** Adding fields is backward compatible. Renaming or removing one is
not. Bump `PIPELINE_VERSION` in `src/docintel/__init__.py` whenever outputs can change for
the same input, so stored results can be traced to the code that produced them.

---

## 5. Stage 1: loading and limits

`ingest/loader.py`

- **Type sniffing by magic bytes**, never by filename or `Content-Type`: `%PDF`, PNG, JPEG,
  TIFF. Anything else → `415 unsupported_document`.
- **Images become one-page PDFs** (`pymupdf.convert_to_pdf`), so the rest of the pipeline
  handles one format. An image has no text layer, so it is routed to OCR.
- **Limits**: `DOCINTEL_MAX_UPLOAD_MB` (413), `DOCINTEL_MAX_PAGES` (413),
  password-protected PDFs (422 `encrypted_document`), unreadable files (422 `corrupt_document`).
- **`PDF_LOCK`**: PyMuPDF is not thread-safe. Every call into a `pymupdf.Document` (routing,
  text extraction, rendering) runs under this lock. OCR, the slow part, runs in parallel
  outside it on numpy arrays.

---

## 6. Stage 2: digital vs. scanned routing

`ingest/router.py`. The decision is **per page**, because real PDFs mix the two: a digital
invoice with a scanned receipt appended, for example. The rules run in this order:

| # | Condition | Route | Why |
|---|---|---|---|
| 1 | `DOCINTEL_FORCE_OCR=true` | scanned | Escape hatch for broken text layers |
| 2 | ≥ `digital_min_words` (8) words and < 5% unmappable glyphs | **digital** | A usable text layer is exact, free and instant. An "OCR'd scan" (image + invisible text) also lands here, and that text is used |
| 3 | Enough words but ≥ 5% garbage (U+FFFD, private-use, control chars) | scanned | Fonts without a ToUnicode map give glyph soup, so OCR the pixels instead |
| 4 | Images cover ≥ 25% of the page | scanned | A scan with a few stray text objects (page stamps, Bates numbers) |
| 5 | Some words, no significant images | digital | A sparse but real text page |
| 6 | Nothing | scanned | Blank, or text drawn as vector outlines: only pixels can be read |

Each page records `route` and a human-readable `route_reason`, plus `text_layer_words` and
`image_coverage`, so you can audit routing from the result.

**Digital pages** (`ingest/digital.py`) use `page.get_text("words")`: exact text with exact
boxes, `conf = None` (treated as perfect).

---

## 7. Stage 3: image preprocessing (OpenCV)

`ingest/preprocess.py`. Scanned pages are rendered at `DOCINTEL_OCR_DPI` (300) in grayscale,
then go through these steps **in this order**. The order matters, and each choice was
measured on the synthetic scans (§26).

| Step | What | Recorded in `quality` |
|---|---|---|
| 0. Paper (photos) | Find the sheet on a darker desk by its four edges, undo the perspective | `paper_flattened` |
| 1. Blur score | Variance of the Laplacian over content tiles (below) | `blur_score`, `blurry`, `severely_blurry` |
| 2. Speckle removal | 3×3 median filter if salt-and-pepper fraction > 0.05% | `steps: despeckled(…)` |
| 3. Denoise | `fastNlMeansDenoising`, strength from the measured noise σ | `steps: denoised(sigma=…,h=…)` |
| 4. Background normalization | Divide by an estimated paper background, then stretch | `contrast_before/after`, `background_normalized` |
| 5. Orientation | 0/90/180/270 via Tesseract OSD (fallback: OCR vote) | `rotation_deg`, `orientation_method`, `rotated_N_cw` |
| 6. Deskew | Projection-profile angle search, rotate on an expanded canvas | `skew_deg`, `deskewed_±N.NNdeg` |
| 6b. Rows | Straighten rows bent by a curled ticket or a tilted camera (§7.5b) | `rows_straightened(bend,fan,tilt)` |
| 7. Sharpen | Unsharp mask, only if the page was blurry | `steps: unsharp_mask` |
| opt. | CLAHE (`DOCINTEL_CLAHE`), adaptive binarization (`DOCINTEL_BINARIZE`) | `steps: clahe`, `binarized` |

### 7.1 Blur detection

The classic measure is the variance of the Laplacian: sharp edges give a high variance.
Over a whole page it is unreliable, because white margins pull it toward zero and a mostly
empty page looks "blurry". So `blur_score()`:

1. applies a 3×3 median first (so JPEG/speckle noise does not look like sharp edges),
2. splits the page into an 8×8 grid and keeps only **content tiles** (pixel std ≥ 12),
3. returns the median of the top half of those tiles' Laplacian variances.

Calibration on the synthetic set (300 dpi): sharp pages 860–3200, Gaussian blur σ=1.3 → 104,
150 dpi re-scan → 162, heavy blur σ=3.6 → 15. Hence the defaults
`DOCINTEL_BLUR_THRESHOLD=120` (sharpen and flag `blurry_page`, soft) and
`DOCINTEL_SEVERE_BLUR_THRESHOLD=35` (`poor_scan_quality`, **hard**: a person must look).

Photos (image files, or a sheet found on a desk) have their own scale, because a camera spreads the text over fewer
pixels in less light: `DOCINTEL_PHOTO_BLUR_THRESHOLD=30` and `DOCINTEL_PHOTO_SEVERE_BLUR_THRESHOLD=12`. With the scan
thresholds, readable photos (17–80) were all rejected.

### 7.1b Size of a photo

An image file has one point per pixel, so rendering it at 300 dpi enlarges a phone photo four times: 200 megapixels, up
to 80 seconds, and worse text. Images are rendered at `DOCINTEL_OCR_MAX_MEGAPIXELS=8.5`, the size of a Letter page at
300 dpi.

### 7.2 Denoising before background normalization

Background normalization divides the image by its estimated background. In dark regions
(shadows, a low-contrast scan), that division **amplifies noise**. Denoising *after*
normalization gave a word recall of 0.27 on the combined-defects scan; denoising *before*
gave 0.99–1.00. The noise level is measured with Immerkær's estimator on the paper area,
and the NL-means strength is `h = clip(6 + 1.5σ, 8, 25)`. NL-means always runs (about
0.2 s/page), because the cheaper "is it noisy?" detectors missed real noise.

### 7.3 Background normalization (contrast cleanup)

`normalize_background()` estimates the paper with a morphological dilation (removes text)
followed by a 21-px median blur, divides the page by it (flattening shadows and uneven
lighting), then stretches the 0.5–99.5 percentile range to full contrast. This beat global
histogram equalization and CLAHE on every synthetic variant. CLAHE is **off by default**:
on a normalized, noisy page it amplified paper texture into 900+ junk "words".

### 7.4 Orientation (0/90/180/270)

`ocr.detect_orientation()` uses Tesseract OSD (`--psm 0`). Its `Rotate` value is the
**clockwise** correction (verified empirically: a page scanned 90° clockwise → OSD 270 →
rotate 270° clockwise → upright). When OSD fails or reports a confidence below
`OSD_MIN_CONF` (2.0), the fallback OCRs all four rotations with a fast pass and keeps the
one whose words have the highest total confidence (`orientation_method: "ocr_vote"`).

### 7.5 Deskew

`estimate_skew()` binarizes a ≤1000 px copy (Otsu, inverted), then searches the angle that
maximizes the sum of squared differences of the horizontal projection profile. Text lines
become sharp peaks when they are horizontal. Coarse search in 0.5° steps within
±`DOCINTEL_DESKEW_MAX_ANGLE`, then fine 0.05° steps. Accuracy on the synthetic scans is
within 0.05°. Pages are rotated only if |angle| ≥ 0.15°. The rotation expands the canvas
(nothing is cropped) and fills with white.

### 7.5b Paper and rows in photos

A phone photo is not a scan: the camera is not parallel to the paper, and a ticket from a roll curls. Then a label and
its amount are no longer on the same row, and Tesseract reads them as two.

- `find_paper()` looks for four sides with a real edge and something darker outside each one. It returns nothing for a
  scan, which fills its page, and for a ticket on a table of the same tone.
- `estimate_row_shape()` needs no visible edge. It tries small bends, fans and tilts of the rows and keeps the one that
  stacks the letters into the sharpest rows, the same idea as the deskew. Below a 5% gain it changes nothing.

On the 33 photos and 33 scans of the courier set, the share of printed values that OCR got right rose from about 55% to
98% for photos, and from 94% to 99% for scans (with the amount repairs of §8).

### 7.6 Coordinates: mapping OCR boxes back

Every geometric step (90° rotations, deskew) returns a 3×3 matrix. `Preprocessed.matrix`
composes them (original pixels → processed pixels). OCR runs on the processed image, and
each word box is mapped back with the **inverse** matrix (`Preprocessed.to_original`, which
maps all four corners and takes their bounding box), then scaled from pixels to points
(`72 / dpi`). That is why citations land on the right ink of the page as uploaded, even
for a rotated, skewed scan. A test checks this
(`test_ocr_bbox_lands_on_the_ink_of_a_skewed_scan`). The perspective of a photo is part of the matrix; the bend of the
rows is not a matrix, so it is undone first (`RowShape.offset`).

---

## 8. Stage 4: OCR (Tesseract)

`ingest/ocr.py`

- **Engine**: LSTM (`--oem 1`), language `DOCINTEL_TESSERACT_LANG` (`eng`; use e.g.
  `eng+spa` for Spanish documents after installing the traineddata).
- **Page segmentation**: `--psm 6` (one uniform block). On the synthetic set it had the best
  word recall. `psm 3` (automatic) silently **dropped whole noisy regions**: 20 words on the
  combined-defects scan. `psm 11` (sparse) read dashed rules as junk words.
- `preserve_interword_spaces=1`. Words with conf < 5, or non-alphanumeric words with
  conf < 50, are dropped as noise.
- **Low-confidence re-read** (`reread_low_confidence`): page-level segmentation struggles
  when font sizes are mixed. A 26 pt bold "Invoice" title came out as `| n VO i ce` (76%).
  After OCR, each **column segment** whose mean confidence is < 85 is cropped and re-read
  as a single line (`--psm 7`, also at half scale if the text is taller than 60 px). The
  re-read replaces the original only if it is at least 5 points more confident. Result:
  `Invoice` at 95%, recorded as `steps: reread_N_low_conf_segments`.
- **Missed text** (`recover_missed_text`): on narrow tickets Tesseract reads "AIRPORT FEE" and skips its "111.95 E".
  No confidence score reports a word that is not there, so the ink decides: every run of ink without a confident word is
  read alone. A re-read can never remove a word that was read well.
- **Ghosts**: a second copy of a word in a box of a few pixels is dropped.
- **Amount repairs** (`repair_amounts`): `RD$2, 764.36` → `RD$2,764.36`, `RD$S05.04` → `RD$505.04`. If a repair is
  wrong, the totals stop adding up and a person looks at the document.
- **Threads**: `OMP_THREAD_LIMIT=1` per Tesseract process, with `DOCINTEL_OCR_WORKERS` (4)
  pages in parallel. That is faster than one multi-threaded Tesseract.
- Per page it records `ocr_word_count` and `ocr_mean_conf`. A mean below 80 adds the soft
  reason `low_ocr_confidence`.

Measured OCR word recall over the 19 scanned variants: **0.987**. Every variant is ≥ 0.977
except the deliberately unreadable heavy blur (0.73), which is routed to review by the
blur gate. OCR takes about 1 s per page on an M4 Max.

---

## 9. Stage 5: line assembly and line ids

`ingest/layout.py` turns words (digital or OCR) into lines:

1. **Rows**: words are sorted top-to-bottom and grouped when they vertically overlap ≥ 50% of
   the median row height (robust to slight skew and mixed font sizes).
2. **Columns**: inside a row, a horizontal gap wider than 1.8 average character widths
   becomes **two spaces**. The prompt tells the model that two spaces mean a column
   gap, so `Subtotal  $120.50` keeps label and value distinct.
3. **Ids**: `p{page}-l{n}`, numbered top to bottom per page. The model cites these ids, the
   grounder resolves them, and the API returns them.
4. **Spans**: each line keeps the character span of every word, so the grounder can narrow
   a citation's bbox to the exact words that matched (e.g. only `$120.50`, not the label).
5. Line `conf` is the mean word confidence (`None` for digital text).

---

## 10. Stage 6: structured LLM extraction

### 10.1 The schema (`extract/schema.py`)

`extraction_schema()` generates a JSON schema from `FIELD_SPECS`:

```
{ document_type: "invoice"|"receipt"|"other",
  fields: { <each field>: { found: bool, line_ids: [str], value: str,
                            confidence: "high"|"medium"|"low" } },
  line_items: [ { line_ids, description, quantity, unit_price, tax, amount } ],
  notes: str }
```

It was designed to fit **both** providers' constrained decoding:

- Claude structured outputs: `additionalProperties: false` everywhere, every property
  required, **no union types** (`["string","null"]`), no `oneOf`, no numeric/length
  constraints, well under the limits on optional and union parameters. Absence is
  `found: false, value: ""`, not `null`.
- Ollama's `format` parameter: the same schema works as is.
- `found` comes first, so the model commits to presence before it writes a value.
- A test (`test_schema_respects_structured_output_limits`) fails if anyone adds a union,
  a constraint or an open object.

The **lenient parser** (`LLMExtraction`) then accepts small deviations: `"true"` for true,
a bare string for `line_ids`, numbers for values, missing fields (filled in as not found),
unknown document types (→ `other`), `found: true` with an empty value (→ not found). A model
answer is never rejected for formatting the verifier can handle.

### 10.1b The short format of local models (`extract/compact.py`)

A local model spends about 90% of its time **writing**, and most of the schema above is scaffolding: `"found"`,
`"line_ids"` and `"confidence"` for every field, seven keys for every row. With `DOCINTEL_OLLAMA_COMPACT=true` (the
default) the model writes one string per value instead:

```
fields      "subtotal | p1-l14 | h | RD$301.75"            name | line | confidence h, m, l | value
line_items  "p1-l12 | FLETE AEREO | tax 48.87 | amount 271.50"
```

`expand()` turns it back into the full format, so grounding, checks and routing do not know the difference. It is a
third of the tokens, with the same evidence: a line for every value. Two lessons from building it:

- **Name the columns, do not count them.** With `a | | | 48.87 | 271.50` the model slipped one column now and then.
- **Lost format never becomes a guess.** A value without its line gets low confidence. A number without its column is
  not used, and the sums fail.

Claude keeps the full schema: it is fast at writing, and the short format has not been measured there.

### 10.2 Prompts (`extract/prompts.py`)

- **System prompt**: static, and therefore cacheable (Claude caches it with
  `cache_control`). It states the job, the line-id convention, "copy as printed", and
  **never compute or fix arithmetic** (a model that "helpfully" corrects a wrong total hides
  exactly the error the math checks exist to find). The field list is generated from
  `FIELD_SPECS`.
- **User prompt**: the document as numbered lines (`[p1-l7] Subtotal  $120.50`), one header
  per page (digital/OCR and mean OCR confidence), and a marker on low-confidence OCR lines
  (< 70%). On escalation, a "reviewer feedback" block is appended (§15).

### 10.3 Why grounding is not done by the model's native citations

Claude has native document citations, but the API **rejects citations combined with
structured outputs** (`output_config.format`). Local models have no citation feature at
all. So the model returns line ids, and **deterministic code verifies them** (§12). The
result is the same on every provider, and the check is independent of the model.

---

## 11. Stage 7: normalization

`extract/normalize.py`. Every value is normalized by its field `kind`:

| Kind | Examples in → out |
|---|---|
| money | `$1,234.50` `1.234,50 EUR` `RD$ 3,540.00` `(12.00)` `-$393.25` `12.00-` `1'234.50` `1 234,56` → `1234.50`, `-12.00`, … |
| percent | `8.25%` `21 %` → `8.25`, `21` |
| date | `03/15/2026` `15 Mar 2026` `March 15, 2026` `2026-10-26 14:32` `15 de marzo de 2026` `05-Jan-26` → ISO |
| currency | `$` → `DOCINTEL_DOLLAR_CURRENCY` (USD), `RD$` → DOP, `US$`, `CA$`, `MX$`, `€`/`euros` → EUR, `£`, `¥`, ISO codes |
| text | whitespace collapsed |

Things to know before you change it:

- **Decimal separator is inferred per document** (`infer_decimal_separator`): `1.234,50`
  and `246,12` vote for a comma. The hint resolves ambiguous tokens: `1,234` is 1234 in
  a US document and 1.234 in a European one.
- **OCR digit fixes**: in a mostly-digit token, `O/o → 0` and `l/I/| → 1` (`1,2O4.0O` →
  `1204.00`). Words are left alone.
- **Ambiguous numeric dates** follow `DOCINTEL_DATE_ORDER` (MDY default, DMY for most of the
  world). A day > 12 disambiguates automatically (`15/03/2026` is always March 15).
- **Discount** is stored as a positive amount whatever its printed sign.
- All arithmetic uses `Decimal`, never `float`.

---

## 12. Stage 8: grounding citations

`extract/grounding.py`. For each value the model returned with its cited `line_ids`:

1. **Match inside the cited lines**, with a matcher chosen by kind:
   - money: any number token in the line whose parsed value equals the value (`130.44`
     matches `$130.44`, and `USD 130.440` matches too),
   - percent, currency: parsed/normalized equality,
   - date: any date in the line equal to the parsed date (so `2026-03-15` grounds on
     `03/15/2026`), falling back to text,
   - text: fuzzy word-window match (`SequenceMatcher`, quick-ratio prefilter), ≥ 0.85
     similarity (0.75 for line-item descriptions). This absorbs OCR noise such as
     `Hardvvare`.
   An exact match gives **`exact`** and a fuzzy one gives **`fuzzy`**.
2. **If the cited lines don't contain it, search the whole document.** If found, the status
   is **`relocated`**: the citation is corrected to the occurrence nearest the cited line, and
   an issue is recorded. The model read the value right but pointed at the wrong line. That
   is a soft reason, not a failure.
3. **Otherwise the status is `ungrounded`**: the value is not printed anywhere. That is a
   **hard** reason. It is how the system catches a model that computed, guessed or
   "corrected" a value.

The citation's `bbox` is narrowed to the matched words (via the line's character spans),
and the **minimum OCR confidence of those words** is returned. That number feeds the field's
confidence, so a total read from a 72%-confidence word cannot be auto-approved even if
everything else is perfect.

---

## 13. Stage 9: deterministic math verification

`verify/arithmetic.py`. All checks use `Decimal` and tolerance `DOCINTEL_MATH_TOLERANCE`
(0.01) after rounding half-up to cents.

| Check | Rule | Notes |
|---|---|---|
| `line_item_<n>_extension` | quantity × unit price = amount | only when all three are present |
| `items_sum_to_subtotal` | Σ amounts = subtotal | a row without an amount counts as 0, so the check still runs |
| `line_taxes_sum_to_tax` | Σ tax of each line = tax | documents with a tax column (ITBIS per line) |
| `items_sum_to_total` | Σ amounts = total | receipts without subtotal/tax/discount/shipping |
| `tax_matches_rate` | rate% × base = tax | tries base = subtotal − discount, subtotal, subtotal − discount + shipping |
| `total_reconciles` | subtotal − discount + shipping + tax = total | falls back to tax-inclusive (VAT-included receipts) |
| `no_negative_amounts` | no negative money except discount | credit notes would need a new document type |
| `due_date_not_before_issue` | due ≥ issue | failure → `date_inconsistency` |

Each check records `expected`, `actual`, `delta`, a human-readable `message` and the
`fields` it involves. A failed check is a **hard** reason (`math_mismatch`). Missing inputs
make a check **absent or `skipped`**, never failed. A missing field is caught separately as
`missing_required_field`.

Math is also **evidence** for confidence (§14): two independent readings (the line items
and the subtotal) that agree make a misread very unlikely.

---

## 14. Stage 10: confidence and routing

`routing/confidence.py`

### 14.1 Field confidence (computed from evidence, not trusted from the model)

```
confidence = grounding × ocr_quality × model_self_report × parseable

grounding     exact 1.0 | fuzzy 0.9 | relocated 0.8 | ungrounded 0.0
ocr_quality   1.0 for digital; OCR: clamp(0.55 + (min_word_conf − 60) × 0.0125, 0.3, 1.0)
              (96 → 1.0, 90 → 0.93, 80 → 0.80, 70 → 0.68)
self-report   high 1.0 | medium 0.9 | low 0.6      (can only lower the score)
parseable     1.0, or 0.3 if the value cannot be parsed as its kind
```

Then math evidence is applied (`apply_math_evidence`):

- **passing check**: each *grounded* field in it keeps only 25% of its doubt
  (`1 − (1 − c) × 0.25`, so 0.8 → 0.95),
- **failing check**: each field in it is capped at 0.4.

**Ungrounded values are never boosted.** A total the model computed reconciles perfectly
with the other numbers, and that is exactly the error grounding exists to catch.

Line items: grounding of the amount and the description (the worse one) × OCR quality.

### 14.2 Document confidence and the decision

Document confidence = the **minimum** over found fields, required fields (0 if missing) and
line items. One weak link is enough to require a look.

Two values are capped at 0.6, because they can be printed, well read, and still be the wrong thing: an invoice number
without a label such as FACTURA or Invoice on its line or just above (`check_number_label`; on a ticket without a
number, models offer the customer code), and an unlabelled customer right under the vendor (`check_customer_place`;
it is usually the branch).

**Hard reasons** (any one → `needs_review`):

| Code | When |
|---|---|
| `unsupported_document_type` | model says `other` |
| `missing_required_field` | a field in `DOCINTEL_REQUIRED_FIELDS` is absent |
| `ungrounded_value` | a value (or line item) is not printed anywhere |
| `unparseable_value` | a money/date/percent value cannot be parsed |
| `math_mismatch` | a math check failed |
| `date_inconsistency` | due date before issue date |
| `poor_scan_quality` | a page's blur score < severe threshold |
| `no_text` / `extraction_failed` | nothing readable / every model attempt failed |

**Soft reasons** (lower or explain the score): `citation_corrected`, `blurry_page`,
`low_ocr_confidence`, `low_confidence_field`.

**Decision**: `auto_approved` if there is no hard reason **and** confidence ≥
`DOCINTEL_AUTO_APPROVE_THRESHOLD` (0.85); otherwise `needs_review`.

Calibration from the evaluation (rules baseline, which makes errors): found fields scored
≥ 0.85 were **100% correct** (255 fields), while those below 0.85 were 56–86% correct. The
threshold separates the two (§20).

---

## 15. Stage 11: escalation

`pipeline.py`. After the fast attempt:

```
escalate if  escalation_enabled
         and provider.supports_escalation          (the two tiers really differ)
         and (fast attempt failed  or  decision needs_review with an ESCALATABLE reason)
```

`ESCALATABLE` covers reasons a better reader can fix: missing/ungrounded/unparseable
values, math and date mismatches, `other` document type, low-confidence fields, failed
extraction. **`poor_scan_quality` alone does not escalate**: a stronger model cannot read
pixels that are not there.

A thinking pass costs 15 to 200 seconds with a local model, so `assessment.worth_a_second_look` first asks if it can
change anything. It scores the same answer again **as if the model had been sure of every value**. If that is still not
enough for a reason that no reading can change, a person decides now:

- the value was found exactly where the model said, and only the OCR is weak;
- the sums fail, but every amount printed between the first item and the total was copied exactly and used
  (`nothing_left_to_read`): the mistake is on the paper.

Measured on the 100 courier invoices: of 15 second readings that these rules now skip, none had led to an approval.

Two mistakes are repaired with arithmetic, without a second reading, and only when the sums prove the repair to the
cent: `fix_swapped_columns` (tax and amount the wrong way round) and `drop_headings` (a package title taken for an item).

`Pipeline._token_limit` caps every answer by the length of the document, plus `DOCINTEL_OLLAMA_THINK_TOKENS` for the
thinking. Without it the model once thought for 217 seconds about a line that the scan had destroyed. At the limit,
the first answer stays and goes to a person.

The strong tier gets the same prompt plus **reviewer feedback** (`assessment.feedback_for`)
in plain language: "*total: value "$999.99" was not found anywhere in the document. Copy
values only from the document text.*" The feedback names the problem and **never the
expected answer**, so the strong model cannot simply echo it.

If the strong attempt returns valid output, its assessment replaces the fast one. It went
through exactly the same grounding, math and confidence checks, so escalation can never
approve something the checks would block. Both attempts are listed in `attempts` with
their latency, tokens and cost.

Tier mapping:

| Provider | fast | strong |
|---|---|---|
| ollama | qwen4, `think: false` | qwen4, `think: "medium"` |
| anthropic | `claude-haiku-5-5`, effort `low` | `claude-sonnet-5-5`, effort `medium` |
| rules | rules-v1 | (no escalation) |

---

## 16. LLM providers: Ollama, Claude, rules

### 16.1 The interface (`llm/base.py`)

```python
class LLMProvider(ABC):
    name: str
    supports_escalation: bool = True
    def model_for(self, tier: Tier) -> str: ...
    def complete_json(self, request: LLMRequest) -> LLMResponse: ...   # schema-constrained JSON
    def health(self) -> dict: ...
    def close(self) -> None: ...
```

`LLMRequest` = system, user, schema, tier, document. `LLMResponse` = data (dict), provider,
model, tier, latency, input/output tokens, cost in USD, raw text and meta. Providers raise:

- `LLMUnavailableError` (503): the provider is down, misconfigured or rate-limited. **It
  propagates**: the API answers 503 and an async job is marked failed. A document is never
  silently sent to review because the model was offline.
- `LLMError` / `LLMOutputError` / `LLMRefusalError` (502): this attempt failed. The pipeline
  records it, escalates, and if every attempt fails, returns `needs_review` with
  `extraction_failed`.

`llm/factory.py` maps `DOCINTEL_LLM_PROVIDER` to a class. That mapping is the only
switch.

### 16.2 Ollama (default: local, offline, $0)

`llm/ollama.py` calls Ollama's native `POST /api/chat` with:

```json
{"model": "qwen4", "stream": false, "format": <schema>, "think": false | "medium",
 "keep_alive": "30m",
 "options": {"temperature": 0, "seed": 7, "num_ctx": 65536},
 "messages": [{"role": "system", ...}, {"role": "user", ...}]}
```

- **Configured to match your Qwen Code setup** (`~/.qwen/settings.json`): same server
  (`127.0.0.1:11434`), the same `qwen4` model (qwen4_moe, 56.8B, NVFP4, 35 GB, vision +
  tools + thinking) and the same 65 536-token context. Ollama therefore keeps **one** loaded
  instance for both tools. A different `num_ctx` would force a 35 GB model reload when you
  switch between Qwen Code and docintel.
- **Native API, not the OpenAI-compatible `/v1`**: `format` with a JSON schema gives
  grammar-constrained output, and the native `think` levels control reasoning per tier.
- `temperature 0` + fixed `seed`: the same document gives the same answer.
- A model that does not support thinking gets an automatic retry without `think`.
- Errors: connection refused → hint `ollama serve`; 404 → hint `ollama pull <model>`;
  `done_reason: length` → the answer was cut off (§15, `_token_limit`).
- `health()` lists installed models via `/api/tags` (`qwen4` matches `qwen4:latest`).

Measured on the M4 Max: about 11 s cold load, then about 5 s per document on the fast tier (about 460 output tokens)
and 15–45 s for a thinking escalation, which 2 of 100 courier invoices need.

To use a different local model: `ollama pull <model>`, then set
`DOCINTEL_OLLAMA_FAST_MODEL` / `DOCINTEL_OLLAMA_STRONG_MODEL`. For example, use a small
fast model for the fast tier and qwen4 with thinking for the strong tier, then rerun
`docintel eval`.

### 16.3 Anthropic Claude (production)

`llm/anthropic.py`, using the official `anthropic` Python SDK:

```python
client.messages.create(
    model="claude-haiku-5-5",                       # or claude-sonnet-5-5 for the strong tier
    max_tokens=16000,
    system=[{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
    messages=[{"role": "user", "content": document_prompt}],
    output_config={"effort": "low",                  # strong tier: "medium"
                   "format": {"type": "json_schema", "schema": schema}},
)
```

- **Fast tier: Claude Haiku 5.5** at effort `low`. It costs $0.10 / $0.50 per million
  input/output tokens for prompts up to 100K tokens ($0.50 / $2.50 above), which is
  about $0.0005 per typical invoice.
- **Escalation: Claude Sonnet 5.5** at effort `medium`, $2 / $10 per MTok.
- **No `temperature` / `top_p` / `thinking` parameters.** Current models reject non-default
  sampling with a 400, and thinking depth is controlled only by `effort`. A test enforces
  this.
- **Structured outputs** via `output_config.format`, the same schema as Ollama.
- **Prompt caching**: the static system prompt carries `cache_control`. When it is long
  enough to be cached, repeated calls bill it at 0.1×.
- **Server-side refusal fallback (enabled on the Sonnet tier).** Sonnet 5.5 can stop with
  `stop_reason: "refusal"` when a safety classifier declines a request. The strong tier
  therefore calls `client.beta.messages.create(..., betas=["server-side-fallback-2026-07-01"],
  fallbacks="default")`, which lets the API retry on a fallback model, routed by refusal
  category. Haiku 5.5 has no server-side fallback. A refusal there raises
  `LLMRefusalError`, which escalates to Sonnet. To disable the fallback, set
  `DOCINTEL_ANTHROPIC_SERVER_FALLBACKS=false`.
- **`stop_reason` is always checked** before the content is read: `refusal` →
  `LLMRefusalError`, `max_tokens` → `LLMOutputError` (raise `DOCINTEL_ANTHROPIC_MAX_TOKENS`).
- **Typed SDK errors** are mapped: 401 → `LLMUnavailableError` with an auth hint, 429 (after
  the SDK's own retries, `DOCINTEL_ANTHROPIC_MAX_RETRIES`) and 5xx → unavailable, 400/404 →
  `LLMError`.
- **Cost** is estimated per call from `usage` (input, output, cache read 0.1×, cache write
  1.25×) using the `PRICES` table. Update it when prices change. Unknown model ids are
  priced like Sonnet, so a budget never treats an unknown model as free.
- `health()` makes **no network call** (a readiness probe must not spend tokens).

**Credentials** (you run these yourself; never paste a key into chat or commit one):

```bash
ant auth login          # browser sign-in to the Claude Console; the SDK picks it up
# or
export ANTHROPIC_API_KEY=...   # for servers/CI, from your secret store
```

`ant auth login` needs a Claude Console account (separate from claude.ai). API usage is
billed to the Console organization you pick. If you use Claude Code on the same machine:
Claude Code keeps its own `/login`. If Claude Code warns that this login is expiring or has
ended, run `/login` before going on. Otherwise Claude Code can switch to the `ant` sign-in
without asking, which sends the conversation to that Console organization and bills it.

Then:

```bash
uv run docintel --provider anthropic doctor
uv run docintel --provider anthropic extract data/synthetic/digital_modern_eu.pdf
uv run docintel --provider anthropic eval --gate      # ~29 documents, roughly cents
```

### 16.4 Rules (baseline, CI)

`llm/rules.py` is a deterministic regex reader with the same interface: label rows
(`Subtotal`, `Sales Tax (8.25%)`, `VAT`, `ITBIS`, `Total Due`, `Amount due`), invoice/receipt
number patterns, dates near "Date/Issued/Fecha/Due", "Bill to" blocks, and line items shaped
as `description qty price amount`. It exists to:

1. run CI and the API tests without any model,
2. provide a baseline that *does* make mistakes, which proves the verification layer
   catches them (0 unsafe approvals at 97% field accuracy),
3. serve as a fallback if no model is available at all.

---

## 17. The HTTP API

`api/app.py`, run with `uv run docintel serve` or `uvicorn docintel.api.app:app`. OpenAPI docs
are at `/docs`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/healthz` | liveness (always open) |
| GET | `/readyz` | Tesseract present + provider healthy → 200, else 503 (always open) |
| GET | `/v1/info` | provider, models, escalation, threshold, field catalogue, limits |
| POST | `/v1/extract` | synchronous extraction (multipart `file`) → `ExtractionResult` |
| POST | `/v1/jobs` | asynchronous: store the upload, 202 + `job_id` |
| GET | `/v1/jobs?decision=needs_review&reviewed=false` | the review queue |
| GET | `/v1/jobs/{id}` | job state + result |
| GET | `/v1/jobs/{id}/document` | the original upload (for a review UI) |
| POST | `/v1/jobs/{id}/review` | human decision: approve (with corrections) or reject |
| DELETE | `/v1/jobs/{id}?reason=...` | erase the document and its data; the audit log keeps that it happened |
| GET | `/v1/audit` | who did what, and when |

```bash
# synchronous
curl -F file=@invoice.pdf http://127.0.0.1:8000/v1/extract

# asynchronous + review
curl -F file=@invoice.pdf http://127.0.0.1:8000/v1/jobs          # {"job_id": "...", ...}
curl "http://127.0.0.1:8000/v1/jobs?decision=needs_review&reviewed=false"
curl -H 'content-type: application/json' \
     -d '{"action":"approve","reviewer":"ana","corrections":{"total":"130.44"}}' \
     http://127.0.0.1:8000/v1/jobs/<id>/review
```

Behaviour worth knowing:

- **Auth**: named API keys with roles (`X-API-Key`), single sign-on tokens (`Authorization: Bearer`), or one
  shared `DOCINTEL_API_KEY`. The rules are in `api/auth.py`; how to configure them is in `docs/SECURITY.md`.
  With none configured, only the same machine is served.
- **Uploads are streamed in 1 MB chunks** and rejected as soon as they pass the limit.
- **Concurrency**: one semaphore (`DOCINTEL_MAX_CONCURRENCY`, 2) is shared by synchronous
  requests and job workers, so a burst cannot overload the model or the CPU. The synchronous
  endpoint runs the pipeline in a worker thread, so the event loop stays responsive.
- **Jobs** live in SQLite (`data/runtime/jobs.sqlite3`, WAL mode) and uploads in
  `data/runtime/uploads/`. On startup, jobs left `queued`/`processing` by a crash are
  re-queued.
- **Review** stores the reviewer, the action, corrections (validated against the field
  catalogue), a note, the pipeline's original decision and the final values. These
  corrections are your future labelled data (§20.4).
- Every response carries `x-request-id` (taken from the request or generated). Logs are JSON
  lines with no document content (§24).

---

## 18. The CLI

```
docintel [--provider ollama|anthropic|rules] <command>

  doctor                         check Tesseract (+ osd), the provider, the data dir
  synth  [--set regression|courier] [--count N] [--out DIR]   generate test documents
  extract FILE [--json] [--out F]
                                 human-readable summary (or full JSON) for one document
  eval  [--data DIR] [--out DIR] [--ids ...] [--limit N] [--gate] [--min-field-accuracy X]
  serve [--host H] [--port P]
  key   --name NAME --role uploader|reviewer|auditor|admin
                                 create a named API key
  purge [--days N] [--dry-run]   erase documents past their retention period
  audit [--csv]                  check that the audit log was not altered, and export it
```

`make` shortcuts: `make test`, `make lint`, `make eval` (rules + gate, as CI runs it),
`make eval-ollama`, `make eval-claude`, `make live`, `make serve`.

---

## 19. Synthetic messy test PDFs

`synth/generator.py` + `synth/degrade.py`. Run `uv run docintel synth --out data/synthetic`.
It is deterministic (seeded), so the same 29 files come out every time.

**The courier set** is the one to show a Dominican client: `uv run docintel synth --set courier` writes 100 different
courier invoices to `data/courier/` (`--count N` for another number, `--seed N` for other invoices). `synth/courier.py` draws the 80 mm ticket that
couriers hand out with a package: internal number **and** e-NCF, ITBIS per line, exempt lines marked `E`, one block of
charges per package. Of every ten, three are digital PDFs, three scans, three phone photos (JPEG) and one has a planted
error. Couriers, people and numbers are invented: RNCs start with 9 and cédulas with 999, which are not issued.

The set of 29 below also contains other layouts. It is the regression test: it proves that a change made for one
client did not break the documents of another.

**Templates** (all vendors, customers and items are fictional):

| Template | Layout | Locale cues |
|---|---|---|
| classic | US Letter, "Invoice #:", MM/DD/YYYY, Sales Tax x%, "Total Due", multi-page continuation | USD, `$1,234.50` |
| modern_eu | A4, vendor in a "From" column, "Issued 15 Mar 2026", VAT 21% | `1.234,50 EUR` |
| courier_dr | 80 mm courier ticket, RNC, e-NCF, ITBIS per line, exempt lines | `RD$1,234.50`, `2026.11.18` |
| memo | a non-invoice letter | → must be `other` |

**Scan degradations** (rendered to an image, degraded, wrapped back into a PDF with no text
layer): clean, rotation 90/180/270, skew (+4°, −3°, −6°), Gaussian blur, low contrast,
shadow gradient, speckle, Gaussian noise, JPEG quality 30, 150 dpi re-scan, a combination of
defects, and heavy blur.

**Planted defects** (`must_review: true`, which the pipeline must never auto-approve):
`defect_math_total` (total off by 10.00), `defect_math_line_scan` (one line amount off by
5.00, scanned), `defect_missing_number` (no invoice number), `defect_not_invoice` (memo).

`manifest.json` lists each file with `template`, `kind`, `scan` recipe, `defects`,
`must_review`, a note and **`truth`** (`document_type`, normalized `fields`, `line_items`).
That same format is what you use for real labelled data (§20.4).

---

## 20. Evaluation

`evaluation.py`, run with `uv run docintel [--provider P] eval --data DIR --gate`.

### 20.1 Metrics (in priority order)

| Metric | Meaning | Gate |
|---|---|---|
| `unsafe_auto_approvals` | auto-approved documents with any wrong field, or planted defects | **must be 0** |
| `must_review_recall` | share of defective documents routed to review | **must be 1.0** |
| `errors` | documents that raised | must be 0 |
| `field_accuracy` | correct fields / all fields ("correctly absent" counts) | ≥ `--min-field-accuracy` |
| `document_exact_rate` | documents with every field and line item correct | |
| `line_item_accuracy` | same number of items and same amounts | |
| `straight_through_rate` | auto-approved share of the non-defective documents | |
| `escalation_rate`, latency mean/p50/p95, `total_cost_usd` | operations | |
| calibration | accuracy of found fields per confidence bucket | |

Field comparison: text is compared after `norm_text` (case, punctuation and whitespace
folded) and without accents, because the English Tesseract data cannot print Ñ. `accent_only_differences` counts the
names that differ only in that (install the Spanish data and set `DOCINTEL_TESSERACT_LANG=eng+spa` to read them), money and percent numerically (discount sign ignored), dates and currencies
exactly.

### 20.2 Results on this machine (2026-12-21, 29 documents)

| | ollama (qwen4) | rules baseline |
|---|---|---|
| Unsafe auto-approvals | **0** | **0** |
| Must-review recall | **1.0** | **1.0** |
| Field accuracy | 1.000 | 0.973 |
| Document exact rate | 1.000 | 0.857 |
| Line-item accuracy | 1.000 | 0.964 |
| Straight-through rate (clean docs) | 0.96 | 0.68 |
| Escalation rate | 0.17 | 0 |
| Latency p50 / p95 | 10.7 s / 44.8 s | 0.95 s / 2.6 s |
| Cost | $0 | $0 |

With qwen4, the only clean document sent to review is the heavy-blur scan, on purpose:
`poor_scan_quality` is a hard reason, even though the model read it correctly. Each of the
4 planted defects was caught by the right reason. The rules baseline gets ~3% of fields
wrong, and the verification layer routed every one of those documents to review. That is
the safety property working on a reader that makes mistakes. The Claude provider is
covered by unit tests with a fake client, but this eval has not been run against the live
API (it costs money). Run `make eval-claude` once you have signed in.

**Caveat:** this is a synthetic set made by the same team that built the pipeline. It shows
the mechanisms work. It does not prove accuracy on your real documents. Before trusting
the threshold in production, build a labelled set of real documents (§20.4).

### 20.3 Reading a report

Reports go to `reports/eval-<provider>-<timestamp>.{json,md}`. The Markdown has the metric
table, per-field accuracy, digital vs. scanned, calibration buckets, and one row per
document with its decision, confidence, escalation and hard reasons. When something
regresses:

1. find the document row with `NO` in "All correct",
2. run `uv run docintel extract data/synthetic/<id>.pdf` to see the fields, citations,
   checks and reasons,
3. if a field is wrong *and* the document was auto-approved, that is a safety bug. Fix the
   check or scoring that should have caught it, then add a test.

### 20.4 Evaluating on your own documents

Create a directory with your files and a `manifest.json`:

```json
{"documents": [
  {"id": "acme-0001", "file": "acme-0001.pdf", "template": "real", "kind": "scanned",
   "must_review": false, "truth": {"document_type": "invoice",
     "fields": {"vendor_name": "Acme SRL", "invoice_number": "B0100001234",
                "invoice_date": "2026-11-02", "due_date": null, "currency": "DOP",
                "subtotal": "1000.00", "discount": null, "shipping": null,
                "tax_rate": "18", "tax_amount": "180.00", "total": "1180.00",
                "customer_name": null},
     "line_items": [{"description": "...", "quantity": "1", "unit_price": "1000.00",
                     "amount": "1000.00"}]}}
]}
```

Then run `uv run docintel eval --data path/to/dir --gate`. The review endpoint's
`final_values` (approved with corrections) are exactly these `truth.fields`, so reviewed
production jobs can be exported into a growing evaluation set. Keep real documents out of
git: they hold personal and financial data.

---

## 21. Tests and CI

`uv run pytest`: offline, with no model and no network. About a minute, most of it OCR.

| File | Covers |
|---|---|
| `test_normalize.py` | money/percent/date/currency parsing, OCR digit fixes, separator inference |
| `test_layout_and_routing.py` | line assembly and spans, sniffing, loader limits, encrypted PDFs, routing rules, image uploads |
| `test_preprocess_ocr.py` | blur score, deskew accuracy (±0.2°), rotation matrices, transform round trip, background normalization, OCR of rotated/skewed scans with bbox-on-ink check, heavy-blur flag |
| `test_grounding_math_routing.py` | exact/fuzzy/relocated/ungrounded, every math rule, confidence formula, decisions (computed total caught, printed math error, missing field, threshold) |
| `test_llm_providers.py` | schema limits guard, prompts, Ollama via `httpx.MockTransport` (request shape, think levels, retries, error mapping, health), Claude via a fake client (no sampling params, `output_config`, fallbacks only on Sonnet, refusal, error mapping, cost), factory, rules |
| `test_courier.py` | the courier set, phone photos, split amounts, package rows, planted errors |
| `test_compact.py` | the short answer format, repairs proven by the sums, codes that are not the invoice number, when a second reading is worth it |
| `test_pipeline.py` | escalation with feedback, careless citations, failed attempts, unavailable provider, rules baseline never auto-approves a wrong digital document, scanned end to end |
| `test_api_and_eval.py` | probes, auth, 413/415/422, sync extract, jobs + review queue + validation + 409, failed jobs, eval metrics and gates, CLI |
| `test_auth_audit.py` | named keys and roles, single sign-on tokens, the audit chain, erasing, retention |
| `test_live_ollama.py` | opt-in: real qwen4 (`DOCINTEL_LIVE_TESTS=1 uv run pytest -m live`) |

Test helpers (`tests/conftest.py`):

- `make_settings(**overrides)`: settings isolated from your `.env` and `DOCINTEL_*`
  environment variables, so tests behave the same on every machine.
- `doc_from_rows([...])`: builds a `DocumentText` from text rows (two spaces = column gap,
  `conf=` simulates OCR). Use it to test grounding and decisions without PDFs.
- `ScriptedProvider(fast, strong)`: returns canned JSON or raises per tier, and records
  requests. Use it to test pipeline behaviour.
- `case_pdf(id)`: renders one synthetic case, cached per session.
- `requires_tesseract`: OCR tests are skipped if the binary is missing.

**CI** (`.github/workflows/ci.yml`, Ubuntu 24.04): install Tesseract (+osd) → `uv sync
--frozen` → ruff lint + format check → pytest → `docintel synth` + `docintel eval --gate
--min-field-accuracy 0.90` with the **rules** provider → upload the report as an artifact.
There is no model in CI and no API spend. The gate fails the build if any wrong document is
auto-approved. Ubuntu ships an older Tesseract than Homebrew, so if OCR-dependent numbers
drift there, adjust the test tolerance, never the safety gate.

---

## 22. How to change things (recipes)

Always finish a change with `make lint test eval`. For changes that touch the model or
prompt, also run `make eval-ollama`.

### 22.1 Add a field (e.g. `purchase_order`)

1. `fields.py`: add `FieldSpec("purchase_order", FieldKind.TEXT, "Customer PO number, e.g. PO-4471")`.
   The schema, prompt, normalizer, grounder, API catalogue and eval pick it up automatically.
2. If it is mandatory: add it to `DOCINTEL_REQUIRED_FIELDS` (or the default in `config.py`).
3. `synth/generator.py`: print it in the templates and add it to `Invoice.ground_truth()`.
   Regenerate with `make synth`.
4. `llm/rules.py`: add a regex if the baseline should find it.
5. Tests: `test_schema_respects_structured_output_limits` guards the schema size. Add a
   grounding or decision test if the field has special behaviour. Then `make eval-ollama`.
6. If you add a new **kind** (e.g. `phone`): add a `FieldKind`, a branch in
   `assessment.normalize_value`, and a matcher in `Grounder.match`.

### 22.2 Add a math rule

In `verify/arithmetic.py`, append a `MathCheck` built with `_check(name, expected, actual,
tol, fields, description)`. List the involved fields in `fields`: the confidence boost or
cap follows from that automatically. Skip (don't fail) when an input is missing. Add a
passing and a failing case to `test_grounding_math_routing.py`. Name it so a failure reads
well in the reviewer feedback (§15).

### 22.3 Tune the auto-approve threshold

Run the eval, then look at the calibration table: pick the lowest bucket boundary above
which found fields are ~100% correct on **real** data. Set
`DOCINTEL_AUTO_APPROVE_THRESHOLD`. Raising it is always safe (more review); lowering it
must be backed by an eval with 0 unsafe approvals.

### 22.4 Add or change a hard/soft reason

In `routing/confidence.decide()`, call `hard(code, message, field)` or `soft(...)`. If a
stronger model could fix the problem, add the code to `ESCALATABLE` and a feedback line in
`assessment.feedback_for`. Document the code in §14.2.

### 22.5 Change preprocessing

Edit `ingest/preprocess.preprocess()`. Record every step in `quality.steps`. Keep the
geometric matrix composition correct: any step that moves pixels must return its 3×3
matrix and be composed into `Preprocessed.matrix`, otherwise citations land in the wrong
place. Measure with the scanned subset:

```bash
uv run docintel --provider rules eval --ids $(python -c "import json;print(' '.join(d['id'] for d in json.load(open('data/synthetic/manifest.json'))['documents'] if d['kind']=='scanned'))")
```

and run `pytest tests/test_preprocess_ocr.py`, which includes the bbox-on-ink check.

### 22.6 Spanish (or other) documents

`brew install tesseract-lang` (Ubuntu: `tesseract-ocr-spa`), then
`DOCINTEL_TESSERACT_LANG=eng+spa`. Spanish month names are already parsed. For
day-first dates set `DOCINTEL_DATE_ORDER=DMY`. For a market where `$` means pesos set
`DOCINTEL_DOLLAR_CURRENCY` accordingly (e.g. `MXN`); `RD$` is always DOP.

### 22.7 Add a provider (e.g. another local server)

1. Create `llm/myprovider.py` with a class implementing `LLMProvider`: `model_for`,
   `complete_json` (send `request.system`, `request.user`, constrain output with
   `request.schema`, return `LLMResponse`), `health`, and set `supports_escalation`.
2. Map failures: unreachable/auth/rate limit → `LLMUnavailableError`, bad output →
   `LLMOutputError`, refusal → `LLMRefusalError`, other → `LLMError`.
3. Add it to `ProviderName` in `config.py` and to `llm/factory.py`.
4. Write tests with a mocked transport (see the Ollama tests), then run the eval.

### 22.8 Change models

- Local: `DOCINTEL_OLLAMA_FAST_MODEL` / `_STRONG_MODEL` / `_THINK` levels.
- Claude: `DOCINTEL_ANTHROPIC_FAST_MODEL` / `_STRONG_MODEL` / `_EFFORT`. Add the model's
  prices to `PRICES` in `llm/anthropic.py`, and add it to `FALLBACK_MODELS` if it supports
  the server-side fallback. Check the model's API rules first: some models reject sampling
  parameters, thinking settings or prefill.

### 22.9 Change the prompt

Edit `extract/prompts.py`. Keep "copy as printed", the line-id rule, and "never compute or
fix arithmetic". Those three rules are what make grounding and the math checks meaningful.
Run `make eval-ollama` before and after and compare the reports. Bump `PIPELINE_VERSION`.

### 22.10 Add a synthetic case

Add a `CaseSpec` to `DEFAULT_CASES` (template, seed, scan recipe, defects, `must_review`).
A new defect type needs a branch in `make_invoice`. Regenerate, and update any test that
counts documents (`wrote 29 documents`).

---

## 23. Configuration reference

All settings are environment variables with the `DOCINTEL_` prefix, or lines in `.env` (see
`.env.example`). Source: `src/docintel/config.py`.

| Setting | Default | Notes |
|---|---|---|
| `LLM_PROVIDER` | `ollama` | `ollama` \| `anthropic` \| `rules` |
| `ESCALATION_ENABLED` | `true` | |
| `OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | |
| `OLLAMA_FAST_MODEL` / `_STRONG_MODEL` | `qwen4` | |
| `OLLAMA_FAST_THINK` / `_STRONG_THINK` | `false` / `medium` | `false, true, low, medium, high, xhigh, max` |
| `OLLAMA_COMPACT` | `true` | short answers: a third of the tokens (§10.1b) |
| `OLLAMA_THINK_TOKENS` | `2500` | room for thinking in the strong tier |
| `OLLAMA_NUM_CTX` | `65536` | keep equal to Qwen Code's `contextWindowSize` |
| `OLLAMA_TIMEOUT_S`, `OLLAMA_KEEP_ALIVE` | `300`, `30m` | |
| `ANTHROPIC_FAST_MODEL` / `_STRONG_MODEL` | `claude-haiku-5-5` / `claude-sonnet-5-5` | |
| `ANTHROPIC_FAST_EFFORT` / `_STRONG_EFFORT` | `low` / `medium` | |
| `ANTHROPIC_MAX_TOKENS`, `_TIMEOUT_S`, `_MAX_RETRIES` | `16000`, `120`, `2` | |
| `ANTHROPIC_SERVER_FALLBACKS` | `true` | Sonnet tier refusal fallback (beta) |
| `MAX_UPLOAD_MB`, `MAX_PAGES` | `25`, `20` | |
| `DIGITAL_MIN_WORDS`, `FORCE_OCR` | `8`, `false` | routing |
| `OCR_DPI`, `OCR_WORKERS` | `300`, `4` | |
| `TESSERACT_CMD`, `TESSERACT_LANG`, `TESSERACT_PSM` | auto, `eng`, `6` | |
| `BLUR_THRESHOLD`, `SEVERE_BLUR_THRESHOLD` | `120`, `35` | scans |
| `PHOTO_BLUR_THRESHOLD`, `PHOTO_SEVERE_BLUR_THRESHOLD` | `30`, `12` | photos |
| `OCR_MAX_MEGAPIXELS` | `8.5` | size at which photos are read |
| `DESKEW_MAX_ANGLE`, `CLAHE`, `BINARIZE` | `15`, `false`, `false` | |
| `AUTO_APPROVE_THRESHOLD` | `0.85` | |
| `REQUIRED_FIELDS` | `["vendor_name","invoice_number","invoice_date","total"]` | JSON list |
| `MATH_TOLERANCE`, `DATE_ORDER`, `DOLLAR_CURRENCY` | `0.01`, `MDY`, `USD` | |
| `API_KEY` | unset | one shared key with every permission |
| `API_KEYS` | `[]` | named keys: `[{"name","role","sha256"}]` (`docintel key`) |
| `OIDC_ISSUER`, `_AUDIENCE`, `_JWKS_URL`, `_ROLE_CLAIM`, `_ROLE_MAP` | unset | single sign-on tokens (docs/SECURITY.md) |
| `RETENTION_DAYS` | unset | erase finished documents after this many days |
| `DATA_DIR`, `MAX_CONCURRENCY` | `data/runtime`, `2` | |
| `LOG_LEVEL`, `LOG_JSON` | `INFO`, `true` | |

---

## 24. Operations, security and scaling

- **Logs** are JSON lines on stderr. Each processed document logs one line: document id
  (hash prefix), pages, kind, decision, confidence, hard reason codes, attempts, cost and
  time. **No document text or field values** are logged. Treat `data/runtime/` (uploads +
  results) as sensitive, and set a retention policy (delete old uploads) for your
  deployment.
- **Secrets**: `DOCINTEL_API_KEY` and `ANTHROPIC_API_KEY` come from the environment or a
  secret store. `.env` is git-ignored. The API key is compared in constant time.
- **Untrusted input**: type by magic bytes, size checked while streaming, page limits,
  encrypted PDFs rejected, filenames sanitized before they are stored. PyMuPDF and
  Tesseract parse untrusted files. For a public deployment, run the service in a container
  with no extra privileges and resource limits.
- **Bind address**: `serve` defaults to `127.0.0.1`. Expose it behind a reverse proxy with
  TLS, and configure authentication (docs/SECURITY.md).
- **Data leaves the machine only with `anthropic`**: Ollama and rules are fully local.
- **Scaling out**: the SQLite store and in-process worker pool suit one instance. For
  several instances, replace `api/jobs.py` with Postgres (same methods), move uploads to
  object storage, and use a queue (one consumer runs `Pipeline.process`). The pipeline
  itself is stateless and thread-safe (PDF access goes through `PDF_LOCK`; create one
  `Pipeline` per process).
- **Throughput**: ingest is about 1 s per scanned page. The local model handles about one
  document at a time per loaded model, so `MAX_CONCURRENCY=2` keeps OCR of the next
  document overlapping with the model call. With Claude, raise it (rate limits permitting).

---

## 25. Troubleshooting

| Symptom | Fix |
|---|---|
| `ocr_unavailable` / 503 | `brew install tesseract`, or set `DOCINTEL_TESSERACT_CMD` |
| `doctor`: osd missing | orientation falls back to the slower OCR vote; install the `osd` traineddata |
| `Cannot reach Ollama` | `ollama serve` (or open the Ollama app); check `DOCINTEL_OLLAMA_BASE_URL` |
| `Model 'x' is not installed` | `ollama pull x`, or fix `DOCINTEL_OLLAMA_*_MODEL` |
| First request slow (~11 s extra) | model cold load; `OLLAMA_KEEP_ALIVE` keeps it loaded |
| Model reloads when switching to Qwen Code | make `DOCINTEL_OLLAMA_NUM_CTX` equal Qwen Code's `contextWindowSize` |
| `stopped at the length limit` | raise `DOCINTEL_OLLAMA_THINK_TOKENS`, or `DOCINTEL_OLLAMA_NUM_CTX` for very long documents |
| Anthropic `rejected the credentials` | `ant auth login`, or set `ANTHROPIC_API_KEY` |
| `hit max_tokens` | raise `DOCINTEL_ANTHROPIC_MAX_TOKENS` |
| Everything is `needs_review` with `low_confidence_field` | look at which field and why (`issues`); often `relocated` citations (0.8) or low OCR confidence |
| A rotated scan reads as garbage | check `quality.orientation_method`/`rotation_deg`; install `osd` |
| Wrong dates (day/month swapped) | set `DOCINTEL_DATE_ORDER=DMY` |
| `$` amounts tagged USD on peso invoices | set `DOCINTEL_DOLLAR_CURRENCY` |
| Tests fail only on your machine | tests use `make_settings()`; check you did not import `get_settings()` in a test |

---

## 26. Design decisions and calibration notes

1. **The model reads; code decides.** Grounding, arithmetic and routing are deterministic,
   so they cannot be talked out of a check, and they are identical across providers.
2. **Line-id citations + deterministic grounding** instead of provider-native citations:
   they work with structured outputs and with local models, and catch computed values.
3. **Weakest-link confidence** (minimum, not mean): one doubtful total is enough to need a
   person.
4. **Math as evidence, but never for ungrounded values**: agreeing numbers raise confidence
   only when each number is actually printed.
5. **Hard vs. soft reasons**: hard reasons block approval regardless of score; soft reasons
   only lower it. Severe blur is hard even when the model happens to read correctly,
   because nobody can verify the reading.
6. **Escalation with feedback, never with answers**, and only for problems a better reader
   can fix.
7. **One schema for every provider**, kept inside Claude's structured-output limits and
   guarded by a test.
8. **Preprocessing order was measured, not assumed**: denoise before background
   normalization (0.27 → 0.99 recall on the worst scan); CLAHE off (junk words); PSM 6
   (PSM 3 dropped regions); per-segment re-read for mixed font sizes (title 76% → 95%).
9. **Synthetic data first, real data next**: the synthetic set proves the mechanisms and
   powers CI. Thresholds must be confirmed on labelled real documents, and the review
   endpoint produces exactly that data.
10. **Local by default**: zero spend and no data leaving the machine. Claude is one
    environment variable away for production, with the same interface, checks and
    evaluation.
