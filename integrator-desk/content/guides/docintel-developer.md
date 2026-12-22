---
title: DocIntel, developer guide
platform: docintel
audience: Developer
language: English
order: 42
---
How DocIntel is built, and where to make each change. The full tutorial, with the reason behind each decision, is `docs/TUTORIAL.md`. For installing it at a client, read `docs/SECURITY.md`.

## Run it

```sh
cd ~/AIJOB/docintel
brew install tesseract
uv sync
uv run docintel doctor                 # checks Tesseract, the model and the folders
uv run docintel synth                  # 29 invented documents, some bad on purpose
uv run docintel synth --set courier    # 100 Dominican courier invoices for a demo (docs/DEMO.md)
uv run docintel extract data/synthetic/scan_classic_rot90.pdf
uv run docintel serve                  # http://127.0.0.1:8000/docs
```

The default model is local, through Ollama. Without a model, use `docintel --provider rules …`: it is plain pattern matching, and the automatic tests use it.

## The path of a document

```
file → ingest (PDF text, or OpenCV + Tesseract) → numbered lines
     → LLM: "copy each value and say which line it is on"
     → normalize → grounding → arithmetic → confidence → decision
     → auto_approved, or needs_review → a person
```

The idea behind all of it: **the model proposes, and code proves**. The model never decides that its own answer is good.

## Where to change things

| I want to… | Go to |
|---|---|
| Read a new field | `fields.py`. The prompt, schema, checks and API learn it from there |
| Change what counts as valid | `verify/arithmetic.py`, or a new file in `verify/` |
| Change when a person must look | `routing/confidence.py`, function `decide()` |
| Clean a value before comparing it | `assessment.normalize_value` and `extract/normalize.py` |
| Change what the model is told | `extract/prompts.py` |
| Use another model | `config.py`, or a new file in `llm/` |
| Improve scans | `ingest/preprocess.py` |
| Change the API, queue or audit | `api/app.py`, `api/jobs.py`, `api/auth.py` |
| Change a default | `config.py`. Every setting is an environment variable, `DOCINTEL_<NAME>` |

## Hard and soft reasons

In `decide()`:

- `hard(code, message, field)` always sends the document to a person.
- `soft(...)` is information. It does not stop anything.

If a stronger model could solve the problem, add the code to `ESCALATABLE`. If it cannot, as with an amount above a limit, do not: it would only cost money.

## Recipes

- **A new field:** [DI-01](case:DI-01) is the simplest, [DI-02](case:DI-02) adds a check digit, [DI-03](case:DI-03) adds a tax rule.
- **A business rule:** [DI-04](case:DI-04), [DI-05](case:DI-05).
- **A process with people:** [DI-06](case:DI-06), [DI-12](case:DI-12).
- **An integration:** [DI-08](case:DI-08), [DI-09](case:DI-09).
- **Another model:** [DI-11](case:DI-11).

## Measure before and after

Tests say that the code works. The evaluation says how well it **reads**. You need both.

```sh
uv run docintel --provider rules eval --gate    # seconds, no model
uv run docintel eval --gate                     # with your local model, minutes
```

Look at **unsafe auto-approvals** first: wrong documents that nobody would have looked at. It must be 0. A lower accuracy with 0 unsafe approvals is a better system than the opposite.

The 100% in the README comes from 29 invented documents. Before a real client, collect 100 real ones, with permission, and write the correct answers. `docs/SECURITY.md`, section 6, explains how.

## Check your work

```sh
uv run ruff check src tests && uv run ruff format src tests
uv run pytest
```

## Install it at a client

```sh
uv run docintel key --name erp --role uploader   # give the key to the client's system
cp .env.example .env                             # paste the entry it printed
docker compose up -d
```

- Without authentication, only the same machine is served, and it refuses to listen on the network.
- One installation per company. Whoever can read sees every document.
- Encrypt the disk, make backups, and store the hash of `docintel audit` in another system.

## What has not been tested

- Real documents from Dominican suppliers.
- Sign-in with a real Entra ID or Keycloak. It was tested with tokens signed locally.
- Claude with a live account. The connection was tested with a simulated one.
