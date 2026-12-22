---
title: Support AI Lab, developer guide
platform: lab
audience: Developer
language: English
order: 52
---
A complete assistant in plain Python, without LangChain, so you can follow every step. Start with `app/pipeline.py`: it is the whole diagram as code.

New to AI engineering? Take the course first: [From software engineer to AI engineer](guide:lab-ai-engineer). This page is the map for when you already know the way.

## The path of a question

```
question → input guard → router ─┬─ SQL tool     live packages and invoices
                                 ├─ search       policy documents ─ weak result? rewrite the question, search again
                                 ├─ clarify      something is missing
                                 └─ refuse
         → prompt → model → check the JSON, repair it → check the facts → output guard
```

| I want to change… | Go to |
|---|---|
| What the assistant knows | `data/docs/`, then `make ingest` |
| How it decides what a question is about | `app/llm/router.py` |
| The tone and the instructions | `app/prompting/templates/` |
| What is hidden or refused | `app/prompting/guardrails.py` |
| What it reads from the database | `app/tools/courier_tools.py` |
| How documents are cut and found | `configs/default.yaml`, section `rag` |
| The complete stack with real models | `configs/pro.yaml` |
| Where the vectors live, and the filters | `app/rag/qdrant_store.py` |
| When and how a question is rewritten | `app/rag/agentic.py` |
| Which metric decides | `app/eval/retrieval_bench.py` and `app/eval/ragas_eval.py` |
| Which model it uses | `.env`, or `configs/` |
| The test questions | `app/eval/datasets/gold_qa.jsonl` |

## Two versions of the same system

| | Offline | Complete |
|---|---|---|
| Commands | `make ingest`, `make dev`, `make eval` | `make ingest-pro`, `make dev-pro`, `make eval-pro` |
| Models | none, a program imitates them | Qdrant, real embeddings, neural reranker, the model in `.env` |
| Use it for | tests, labs, breaking things | demonstrations and numbers you can quote |

`make setup-rag` installs the second one, about 1.5 GB. Its results are in `BENCHMARKS.md`.

`configs/default.yaml` holds every setting. A misspelled name is an error, so nothing is ignored silently.

## Which technique for which problem

The question every customer asks is "can we train it with our data?" Usually the answer is no, and here is why:

| The problem | The technique | Why |
|---|---|---|
| A fact that changes every hour | A **tool** (SQL) | Only the database knows the truth now |
| A rule written in a document | **Search** (RAG) | Change the document and the answer changes |
| Tone, format, behaviour | The **prompt** | Minutes to change, free to try |
| Thousands of examples of one style | **Fine-tuning** | When the prompt is not enough, and never for facts |

The Fine-tuning tab demonstrates it with numbers.

## Recipes

- A rule that changes on a date: [LB-01](case:LB-01).
- Another language: [LB-02](case:LB-02).
- More private data to hide: [LB-03](case:LB-03).
- A better answer from the database: [LB-04](case:LB-04).
- A private model: [LB-05](case:LB-05).
- Codes from the manual that the router does not know: [LB-06](case:LB-06).
- Policies on web pages: [LB-07](case:LB-07).
- Documents that only employees may see: [LB-08](case:LB-08).
- Less text for the model, lower cost: [LB-09](case:LB-09).
- Stop an update that makes the answers worse: [LB-10](case:LB-10).
- Keyword search inside Qdrant, for many documents: [LB-11](case:LB-11).

For another embedding model, another vector database, another reranker or a new stage, see "How to change anything" at the end of the [course](guide:lab-ai-engineer).

## Measure

```sh
make eval LABEL=before
# …your change…
make eval LABEL=after
make compare A=before B=after
```

The comparison lists each question that got better or worse. Read those, not only the average.

For the search alone, with real models: `make bench SPLIT=dev` while you try things, and `make bench` once at the end, on the questions that you did not use. For the quality of the answers: `make ragas`.

Then do the labs in `EXPERIMENTS.md`. Each one breaks something on purpose and shows which number moves. `make lab-check` runs them all.

## Check your work

```sh
make check      # style, types, tests, the web page and the labs
```

## From lab to product

What is missing before a real customer can use it:

1. Sign-in, so each customer sees only their own packages. The tools already accept `client_code`. Somebody has to fill it from the session, never from the message.
2. Hide the trace from `/chat`. It includes the instructions of the system.
3. The real date: [LB-04](case:LB-04).
4. The customer's own documents, and 50 real questions as the test set.
5. A connection to their WhatsApp or website, and a way to pass the conversation to a person.
