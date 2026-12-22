# llm-round2-lab

A workbench for learning LLM systems, prompting, RAG and fine-tuning by changing code and measuring what happens. The domain
is customer support for a fictional courier, Palmera Courier. There is no LangChain or LlamaIndex: chunking, BM25, rank
fusion, routing, the repair loop and the metrics are plain, typed Python that you can step through.

## Quick start (mock mode: offline, free, no key)

You need [uv](https://docs.astral.sh/uv/) and Node 22.

```bash
make setup      # Python and frontend dependencies
make seed       # courier database (packages, invoices)
make ingest     # policy documents -> data/index
make test       # offline tests (tests/test_live.py shows how to include a real model)
make eval       # 34 gold cases, about a second
make dev        # API on :8000, UI on http://localhost:5173
```

Then ask something: `make ask Q="Where is AWB-9941-SDQ?"`. Two eval reports are included, so `make compare` shows a real diff
right away. Now open **[EXPERIMENTS.md](EXPERIMENTS.md)**.

`make` lists every command.

## Use a real model

Copy `.env.example` to `.env`, then restart `make dev`.

**Ollama**
```bash
LLM_PROVIDER=ollama
LLM_MODEL=qwen4                 # any model from `ollama list`
LLM_CONTEXT_WINDOW=8192
```

**Any OpenAI-compatible API** (OpenAI, vLLM, Groq, Together, LM Studio, ...)
```bash
LLM_PROVIDER=openai_compat
LLM_MODEL=<model name>
LLM_BASE_URL=https://api.openai.com/v1
LLM_API_KEY=<your key>
```
Set `llm.pricing.openai_compat` in `configs/default.yaml` to see costs; until then they are shown as unknown, not as zero. An eval
run makes up to about 70 calls, because the LLM judge scores every case. Some hosted reasoning models reject
`max_tokens` or `temperature`: adjust `OpenAICompatProvider._payload` in `app/llm/provider.py`.

**Real embeddings and a cross-encoder:** `make setup-semantic`, set `EMBEDDING_BACKEND=sentence_transformers`, then `make ingest`.

## How a request flows

```
question
  -> input guard      app/prompting/guardrails.py   injection patterns, refusal rules, PII redaction
  -> route            app/llm/router.py             rules first, LLM when unsure, a question when still unsure
       -> SQL tool    app/tools/courier_tools.py    live packages and invoices, read-only
       -> retrieve    app/rag/retriever.py          vector + BM25 -> RRF, after a metadata filter
       -> rerank      app/rag/reranker.py           10 candidates -> 4 chunks
  -> prompt           app/prompting/composer.py     template + sources, tokens per section, budget guard
  -> model            app/llm/structured.py         parse -> validate -> repair
  -> grounding        app/rag/citations.py          does each claim trace back to a source?
  -> output guard     app/prompting/guardrails.py   canary leak check, PII
```

`app/pipeline.py` is this diagram as code. Start reading there. Every module opens with its role, how it fails in production, and an
interview talking point. `grep -rn "TRY CHANGING" app configs` lists the lines that are worth breaking.

| Folder | What to look at |
|---|---|
| `app/llm` | provider adapters, retries, sampling math, budget guard, repair loop, router |
| `app/prompting` | four prompt versions, composer, guardrails, A/B runner |
| `app/rag` | three chunkers, embeddings, BM25, index, fusion, reranker, citations |
| `app/tools` | SQLite data with confusable codes, parameterized tools |
| `app/finetuning` | SFT and DPO datasets, leakage checks, LoRA training, technique comparison |
| `app/eval` | gold set, metrics, judge, runner with per-case comparison |
| `labs` | the labs as data, and the script that checks them |

## Fine-tuning

`make finetune-data`, `make finetune-dryrun` and `make finetune-compare` need no GPU and no ML packages.

`make setup-train && make finetune-smoke` really trains a LoRA adapter on a 135M model, in under a minute on a recent laptop. On a
rented GPU, run `uv run --no-sync python -m app.finetuning.train_lora` with `configs/lora_example.yaml`. QLoRA also needs
`uv pip install bitsandbytes` and `load_in_4bit: true`.

## What is simulated, and what is not

- **The mock model is a program.** It reads the real prompt, picks sentences from the supplied sources, and is written to fail like
  a model: broken JSON, invented answers without permission to abstain, obeyed injections. It shows that a mechanism
  works, not how well a real model does. Its latency and price are computed, and labelled as such.
- **Hash embeddings are a stand-in** with a small hand-written synonym list. Use real embeddings before drawing conclusions about
  retrieval quality.
- **`FrozenModel`** in the technique comparison is a lookup table, not a tuned model. Pass `--tuned-model` to test yours.
- **Everything else is real:** routing, BM25, fusion, SQL, validation and repair, guardrails, metrics, and the training script.

## Known limits

- The grounding check compares words and numbers. It misses negation and may flag a correct paraphrase.
- A question that needs live data *and* a policy ("my parcel is on hold, which documents do I need?") gets one route, not both.
- 34 cases show that something broke, not that a change of one or two points is significant.
- `/chat` returns the full trace including the system prompt, and there is no login. Good for learning, not for the internet.
- The rate limiter and the index cache live in one process.

## Docker

`make docker`, then open http://localhost:8000. To reach Ollama on your machine from the container, set
`LLM_BASE_URL=http://host.docker.internal:11434` in `.env`.
