---
title: Support AI Lab, developer guide
platform: lab
audience: Developer
language: English
order: 52
---
A complete assistant in plain Python, without LangChain, so you can follow every step. Start with `app/pipeline.py`: it is the whole diagram as code.

## The path of a question

```
question → input guard → router ─┬─ SQL tool     live packages and invoices
                                 ├─ search       policy documents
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
| Which model it uses | `.env`, or `configs/` |
| The test questions | `app/eval/datasets/gold_qa.jsonl` |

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

## Measure

```sh
make eval LABEL=before
# …your change…
make eval LABEL=after
make compare A=before B=after
```

The comparison lists each question that got better or worse. Read those, not only the average.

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
