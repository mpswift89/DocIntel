# Benchmarks

Real models, real numbers, no mock. The two big tables are written by the programs, never by hand:

```bash
make setup-rag        # once: Qdrant client, sentence-transformers, RAGAS
make ingest-pro       # build the large index
make bench            # the retrieval table
make ragas            # the answer-quality table (needs a real model in .env)
```

## Which search is best?

<!-- retrieval -->
79 answerable questions of the **test** split, 46 documents, 150 chunks. Embeddings `sentence-transformers/all-MiniLM-L6-v2`, reranker `cross-encoder/ms-marco-MiniLM-L-6-v2`, store `qdrant`, rewrites by `qwen4`. Measured on 2026-12-22.

| Search | Recall@4 | 95% interval | Right chunk first | MRR@10 | p50 ms | p95 ms |
|---|---|---|---|---|---|---|
| keyword (BM25) | **0.684** | 0.58 to 0.78 | 0.646 | 0.664 | 0.1 | 0.1 |
| vector | **0.819** | 0.73 to 0.89 | 0.684 | 0.753 | 14.6 | 15.3 |
| hybrid (RRF) | **0.778** | 0.68 to 0.87 | 0.722 | 0.759 | 14.5 | 14.9 |
| hybrid + reranker | **0.829** | 0.74 to 0.91 | 0.696 | 0.766 | 22.3 | 35.1 |
| hybrid + reranker + rewrite | **0.968** | 0.93 to 1.00 | 0.899 | 0.933 | 25.7 | 576.6 |

What each step changed in Recall@4, on the same questions:

| Step | Change | 95% interval | Verdict |
|---|---|---|---|
| keyword (BM25) → vector | +0.135 | +0.04 to +0.23 | real gain |
| vector → hybrid (RRF) | -0.040 | -0.11 to +0.03 | not proven with this many questions |
| hybrid (RRF) → hybrid + reranker | +0.051 | +0.01 to +0.11 | real gain |
| hybrid + reranker → hybrid + reranker + rewrite | +0.139 | +0.06 to +0.22 | real gain |

Recall@4 by type of question:

| Type | n | keyword (BM25) | vector | hybrid (RRF) | hybrid + reranker | hybrid + reranker + rewrite |
|---|---|---|---|---|---|---|
| keyword | 13 | 0.92 | 0.92 | 0.92 | 0.92 | 1.00 |
| paraphrase | 16 | 0.25 | 0.88 | 0.50 | 0.75 | 0.94 |
| exact_code | 10 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| confusable | 14 | 1.00 | 0.93 | 1.00 | 1.00 | 1.00 |
| versioned | 6 | 1.00 | 0.83 | 1.00 | 1.00 | 1.00 |
| typo | 6 | 0.33 | 0.83 | 0.83 | 0.83 | 1.00 |
| spanish | 8 | 0.25 | 0.12 | 0.12 | 0.12 | 0.88 |
| multi_doc | 6 | 0.67 | 0.78 | 0.92 | 0.92 | 0.92 |
<!-- /retrieval -->

**What I decided with this**

- **Vector search is the base.** It beats keywords clearly on questions in the customer's own words.
- **Hybrid alone did not help.** It is better with names of branches and with versions, and worse with paraphrases. It stays because the
  reranker after it needs both kinds of candidates. On its own I would not have kept it.
- **The reranker earns its 8 milliseconds**, but it is a small gain.
- **The rewrite is the big step.** It is also the only slow one: weak questions take about 0.45 seconds more. In this set, which is hard on
  purpose, 36 of 87 questions needed it. Much of the gain is Spanish, because the embedding model only knows English. Without the Spanish questions it is still
  0.91 to 0.98. A multilingual embedding model could do part of this without any call; I have not measured one yet.

**How it was measured.** The questions were written before the first search. 40 were used to choose the prompt and the threshold. The table comes from
the other 87 (79 have an answer in the documents), run once with the final settings.

## Are the answers good?

<!-- ragas -->
24 questions of the test split, answered and judged by `qwen4`; measured on 2026-12-22 in 7.2 minutes. In brackets: the 95% interval.

| Metric | keyword (BM25) | hybrid + reranker + rewrite |
|---|---|---|
| RAGAS faithfulness | **0.77** (0.60 to 0.92), n=20 | **0.94** (0.88 to 0.99), n=23 |
| RAGAS answer relevancy | **0.67** (0.52 to 0.80), n=20 | **0.72** (0.63 to 0.80), n=23 |
| RAGAS context precision | **0.66** (0.45 to 0.85), n=20 | **0.83** (0.67 to 0.96), n=23 |
| RAGAS context recall | **0.82** (0.65 to 0.97), n=20 | **0.98** (0.93 to 1.00), n=23 |
| Expected facts in the answer (checked by code) | **0.69**, n=24 | **0.96**, n=24 |
| Questions without an answer: did not invent one | 8 of 8 | 8 of 8 |

**Is the judge any good?** I changed one number in 12 correct answers and asked it again. Faithfulness fell in 12 of 12, from 0.96 to 0.45 on average.
<!-- /ragas -->

**How to read it**

- *n* is the number of answers that could be judged. When the keyword search found nothing at all, there was no context to judge. So its scores are
  flattered, and the fairest row is "expected facts", which counts all the questions.
- Only sentences that state something are judged. With the greetings included, correct answers got about 0.5 in faithfulness.
- Context precision asks if *one* chunk supports the *whole* answer. Questions that need two documents get 0 even when both were found.
- The one question the complete version missed never reached the search: the router asked for a tracking code. Case LB-06 repairs it.

## And the complete assistant?

`make eval-pro` sends all 127 questions through every step, from the router to the last check. With `qwen4`, on 2026-12-22
([benchmarks/pipeline.json](benchmarks/pipeline.json)): **115 of 127 passed**, half of the answers in less than 1.6 seconds and 95% in less than 3.5.
The 40 tuning questions are included here.

I read the 12 that failed:

| | Questions | What happened |
|---|---|---|
| Never reached the search | 5 | The router asked for a tracking code or refused. LB-06 repairs the ones with a code |
| The search missed | 2 | The passage was not in the first four |
| Right, but the answer key did not know it | 5 | "2 por ciento" instead of "2 percent", or "I do not have *any* information" |

So the next improvement is the router, not the embeddings. Without a metric for each stage I would have guessed wrong.

## What these numbers do not say

- The documents and the questions are invented, and by the same author. Real customers ask stranger things.
- The same model answers and judges. The control group shows that it notices wrong numbers, not that it is impartial.
- Qdrant ran inside the process. The time of a server, with a network in between, is not measured here.
- One machine, one run. A repetition can move a question or two, because the local model is not perfectly repeatable.
