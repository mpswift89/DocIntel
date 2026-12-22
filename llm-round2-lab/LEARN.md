# From software engineer to AI engineer

You can already build software. This course adds what is new: systems whose answers are *probably* right, and how to measure
"probably". There are twelve modules of about an hour. Each one has the same parts:

- **Read**: which file, and what to look for
- **Do**: a change that you make and measure
- **You should see**: the result, so you know if you are on the right path
- **Say it**: the answer for an interview or a customer
- **For a customer**: a solved case in Integrator Desk where the skill is a real request

Three rules make the difference between reading and learning:

1. **Predict before you run.** Write one sentence: "recall will fall, because…". A wrong prediction teaches the most.
2. **Change one thing at a time.** Module 6 shows what happens otherwise. It happened to the author of this project.
3. **Read the questions that changed, not only the average.** The average hides who loses.

## Set up

```bash
make setup && make seed && make ingest && make test   # offline: no model, no key
make setup-rag                                        # Qdrant, real embeddings, reranker, RAGAS (about 1.5 GB)
make ingest-pro                                       # the large document set
```

There are two versions of the same system. You will use both:

| | Offline version | Complete version |
|---|---|---|
| Settings | `configs/default.yaml` | `configs/pro.yaml` |
| Documents and questions | 11 and 34 | 46 and 127 |
| Embeddings and reranker | simple formulas | neural models |
| Vectors | a NumPy file | Qdrant |
| Language model | a program that imitates one | the one in your `.env` |
| Use it to | see a mechanism, break it, run tests | get numbers you can quote |

For a real model, copy `.env.example` to `.env` and set `LLM_PROVIDER=ollama`, `LLM_MODEL` and `LLM_CONTEXT_WINDOW`.

---

## 1. One question, from start to end

**Read** `app/pipeline.py` from `_steps` down. It is the whole system in one function: guard, route, search, prompt, model, check.

**Do**

```bash
make ask Q="How much is the late fee?"
make ask Q="Where is AWB-9941-SDQ?"
uv run --no-sync python -m app.pipeline "How much is the late fee?" --trace | less
```

**You should see** two different paths. The second question never reaches the documents. A package moves every hour, so the answer
comes from the database.

**Say it:** "A language model is one step of the system, and usually not the one that fails. I log each stage, so I can say which one
gave the bad answer: route, search, prompt or model."

## 2. Documents: cleaning and cutting

**Read** `app/rag/ingest.py` and `app/rag/chunkers.py`. A *chunk* is the unit that is found and shown to the model.

**Do** labs 1 and 2 of [EXPERIMENTS.md](EXPERIMENTS.md). Then compare two ways of cutting with real models:

```bash
make bench SPLIT=dev
LAB_CONFIG=configs/pro.yaml uv run --no-sync python -m app.eval.retrieval_bench --split dev --set rag.chunker=recursive_sentence
```

**You should see** the reranked search fall from about 0.89 to 0.83 when the cut ignores the sections. With 36 questions that is two
questions, so the interval is wide. Say "it looks worse", not "it is 6 points worse".

**Say it:** "I cut by structure first and by size second. I check that a complete answer fits in one chunk, because finding the right
document is useless when the sentence is cut in two."

**For a customer:** LB-07, the policies are on web pages. Cleaning them is half of the quality.

## 3. Embeddings and the vector database

An *embedding* turns text into numbers, so that texts with a similar meaning are close. A *vector database* finds the closest ones
quickly, and filters by metadata at the same time.

**Read** `app/rag/embeddings.py`, then `app/rag/qdrant_store.py`. Compare `_filter` there with `_in_force` in `retriever.py`: it is
one rule, written twice, and `tests/test_qdrant.py` proves that both agree.

**Do** lab 12, which removes the filter. Then ask the complete version something without a shared word:

```bash
make ask-pro Q="Is a wedding ring protected if it disappears on the way?"
```

**You should see** the section about jewellery, although the question does not say "jewellery".

**With a Qdrant server** (needs Docker), the index lives outside the program and several copies can share it:

```bash
docker compose --profile qdrant up -d qdrant
QDRANT_URL=http://localhost:6333 make ingest-pro
```

Each ingest writes a new collection and then moves an alias. Nobody ever searches in half an index, and the previous version stays.

**Say it:** "Qdrant did not make my answers better. With the same vectors the ranking is identical, and I have a test for it. I use it
for filters, for sharing and for size. A better embedding model makes answers better."

**For a customer:** LB-08, documents that only employees may see. The permission is a filter, not an instruction.

## 4. Keywords, vectors, or both

**Read** `app/rag/bm25.py` and `reciprocal_rank_fusion` in `retriever.py`. Then read the tables in [BENCHMARKS.md](BENCHMARKS.md).

**Do** lab 3 offline. Then give the vectors more weight, with the real models:

```bash
LAB_CONFIG=configs/pro.yaml uv run --no-sync python -m app.eval.retrieval_bench --split dev --set rag.retriever.alpha=0.8
```

**You should see** that hybrid search did **not** beat vector search here. Everybody recommends hybrid, and on these documents the
average went down a little (not proven: the interval includes zero), because keywords add noise to paraphrased questions. Look at the types: hybrid wins with branches and
versions, and loses with paraphrases. The reranker after it recovers most of the loss.

**Say it:** "I start with hybrid because codes and names matter in business documents, and then I check. In this project it was not
better on average, only for some question types. I kept it because the reranker needs both kinds of candidates, and I can show the table."

**For a customer:** LB-11, keyword search inside Qdrant, with exactly the same scores.

## 5. Reranking

The first search is fast and rough. A *cross-encoder* reads the question and the chunk together, which is slow and precise. So it only
reads the best twenty.

**Read** `app/rag/reranker.py`. **Do** lab 4, and then:

```bash
LAB_CONFIG=configs/pro.yaml uv run --no-sync python -m app.eval.retrieval_bench --split dev --set rag.retriever.fetch_k=5
```

**You should see** recall go down a little with 5 candidates: one question, from 0.89 to 0.86. A reranker can only order what it receives.

**Say it:** "Retrieve wide, rerank narrow. In my test the reranker added 5 points of recall for 8 milliseconds. I look at the recall of
the candidates before I blame the order."

## 6. The agentic step

*Agentic* means that the program looks at its own result and decides what to do next. Here: if the best chunk is weak, a model rewrites the
question and the search runs again. One time, no more.

**Read** `app/rag/agentic.py`. **Do** lab 11, and then with a real model:

```bash
make ask-pro Q="¿Cuándo vencen mis puntos?"
make bench SPLIT=dev
```

**You should see** a `rewrite` stage, and Spanish questions going from almost nothing to almost all. The embedding model only knows
English, and the rewrite translates.

**The mistake to learn from.** The first version of this step helped in Spanish and broke two other questions. I changed two things: the
prompt no longer invited the model to add topics, and the results of both searches were combined instead of keeping one. Recall went to
1.00 on the tuning questions, and I wrote in the code that combining was the reason. Then I measured it alone: **no difference**. The prompt
had done all the work. If you change two things, you know nothing about either.

**The threshold is a measurement too.** The scores of the tuning questions fall into two groups: above 0.57, where every answer had been found, and
below 0.10, where good and bad are mixed. Any limit between 0.2 and 0.5 gave the same result. A limit that only works at 0.437 would be luck.

**Say it:** "It is a loop with a budget. A good question costs nothing, a weak one costs one model call, about 0.4 seconds, and recall went
from 0.83 to 0.97 on questions I had not used for tuning."

**Ask yourself** if a multilingual embedding model would be simpler. It costs no call at all. That is a very good interview question, and an
exercise: see "Another embedding model" below.

## 7. Measuring the search

This is the part that most candidates cannot explain. Take your time.

**Read** `app/eval/retrieval_bench.py` and ten lines of `app/eval/datasets/gold_pro.jsonl`.

| Word | Meaning |
|---|---|
| Recall@4 | Of the passages needed, how many are in the 4 chunks that the model receives |
| MRR | How high the first good chunk is: 1 for the first place, 0.5 for the second |
| dev / test | You tune with one group of questions and report with the other. Otherwise you are grading your own homework |
| 95% interval | The range where the true value probably is. With few questions it is wide |
| Paired | Both searches answer the same questions, so you compare question by question |

**Do** write five questions of your own about `data/docs_pro`, with the passage that answers each. Add them to the file with
`"split": "dev"` and run `make bench SPLIT=dev`.

**You should see** at least one of your questions fail. Questions from another person always find something.

**Say it:** "I write the questions before I look at the results, I tune on a third of them and I report on the rest, with intervals. If the
interval of an improvement includes zero, I say that it is not proven."

**For a customer:** LB-10, stop an update that makes the answers worse.

## 8. Measuring the answers

**Read** `app/eval/ragas_eval.py`. RAGAS asks a language model to judge another one:

| Metric | Question it answers | Low? Look at |
|---|---|---|
| Faithfulness | Is each statement in the sources? | the prompt or the model |
| Answer relevancy | Does it answer what was asked? | the prompt |
| Context precision | Are the useful chunks at the top? | the reranker |
| Context recall | Was all the needed text found? | the search |

**Do** `make ragas` (about 7 minutes with a local model). Then read `benchmarks/ragas.json`: the questions, the answers and the scores.

**Who judges the judge?** The first run gave a faithfulness of 0.5 to answers that were correct. The reason: "Thank you for contacting us"
counts as a statement, and no document supports it. Now only sentences that state something are judged. And in each run some correct
answers are falsified by changing one number. If the score does not fall, the judge is useless. It fell in 12 of 12.

**Say it:** "I use code for what code can check, a judge for the rest, and a control group for the judge. When a number surprises me, I read
twenty cases before I believe it, in both directions."

**For a customer:** LB-06. The evaluation found that a question about an error code never reached the search.

## 9. The prompt, the format and the attacks

**Read** `app/prompting/templates/`, `app/llm/structured.py` and `app/prompting/guardrails.py`. **Do** labs 6, 7 and 8.

**You should see** that permission to say "I do not know" is one line, and that removing it produces invented answers.

**Say it:** "The model's reply is input from an unreliable service. I validate it, I repair it once with the exact error, and I have an
answer for when that fails. For attacks, I assume that the prompt will be broken: what the model must not reveal, it must not receive."

**For a customer:** LB-03, hide bank accounts from the model.

## 10. Speed and cost

**Do**

```bash
make ask-pro Q="What does EXC-13 mean?"
make ask-pro Q="naco brach openning hours"
```

**You should see** where the time goes: almost all of it in the model. The command loads the search models each time, so for the real times
of the search ask twice on the page of `make dev-pro`: they fall to about 20 milliseconds.

**Say it:** "I measure p50 and p95, because the average hides the slow ones. My first questions for cost are: can code answer it, can a
smaller model answer it, and does the prompt carry text that nobody needs?"

**For a customer:** LB-09, send less text without losing the answer (context compression).

## 11. When to fine-tune

**Do** labs 9 and 10, and `make finetune-compare`.

**Say it:** "Facts that change go in the search, live data goes in a tool, behaviour goes in the prompt. I fine-tune when I have a
thousand good examples of a stable behaviour and the prompt has stopped improving."

## 12. In production

**Read** "Known limits" in [README.md](README.md). Choose one and design the solution on one page: what you build, what it costs, how you
know that it works, how you go back.

What is missing here before a real customer: sign-in, hiding the trace, the customer's own documents and questions, a server for Qdrant with
backups, and somebody who reads the conversations that go to a person.

---

# How to change anything

## A new document

1. Create `data/docs_pro/my-policy.md` with `doc_id`, `title`, `doc_type` and `effective_date`, and one `##` for each topic.
2. If it replaces another one, write `superseded_on` in the old one with the same date. Do not delete it: somebody will ask about last year.
3. Add at least two questions to `gold_pro.jsonl`.
4. `make ingest-pro && make test`. A test checks that each expected passage exists word for word.

## Another embedding model

```bash
LAB_CONFIG=configs/pro.yaml uv run --no-sync python -m app.eval.retrieval_bench --split dev --set rag.embedding.model=<name on Hugging Face>
```

The first time it downloads the model. Look at the size before, and at the row "spanish" after. If it wins, write it in `configs/pro.yaml` and
run `make ingest-pro`: vectors of two models can never be mixed, and the fingerprint of the index makes sure of it. Some models want a prefix
such as `query: ` before each question. Read their page, and add it in `SentenceTransformerEmbedder`.

## Another vector database (Pinecone, Weaviate, pgvector)

Everything the rest of the system needs is one method: `search(vector, limit, as_of, only_current, doc_types)`, which returns the position
and the similarity of each chunk. Copy `app/rag/qdrant_store.py`, translate `write`, `search` and `_filter`, add the name to `StoreCfg` and
to `get_index`. Then copy `tests/test_qdrant.py`. When the ranking and the filter tests pass, you are done, and you know it.

## Another reranker, or a paid one

`rerank` in `app/rag/reranker.py` needs a score between 0 and 1 for each pair. After you change it, calibrate `rag.rewrite.min_strength`
again. The numbers of two rerankers do not mean the same.

## Another language model

Only `.env`. Then `make eval-pro LABEL=new-model` and `make compare A=<before> B=new-model`.

## A new stage

Write a function that takes and returns typed values, call it inside `with trace.stage(...)` in `app/pipeline.py`, and give it a switch in
`configs/default.yaml`. Off by default, until a table says that it helps. LB-09 does exactly this.

---

# Show it in an interview

Five minutes, in this order:

1. `make dev-pro`, and ask "I moved house after ordering, can the package go to my new home?". Open the **rewrite** stage: weak search, new
   question, answer with its source.
2. Ask "¿Cuándo vencen mis puntos?". The answer is right, and it is marked **not grounded**. Say why before they ask: the check compares words, and
   the document is in English. It fails to the safe side, a person looks. Then say how you would improve it.
3. Ask "What is the salary of a driver?". It says that it does not know. Say why that is a feature.
4. Open [BENCHMARKS.md](BENCHMARKS.md). Say what won, and what did **not** help.
5. Open `app/pipeline.py`. One function, no framework.
6. Tell the mistake of module 6. Nothing else shows better that you really did this.

Questions to expect:

| Question | The short, honest answer |
|---|---|
| Why no LangChain? | To learn and to debug, I wanted to see each step. In a team that uses it, I know what is behind each class. RAGAS is here because measuring is not the pipeline |
| Is it in production? | No. It is a complete system on invented documents. The missing parts are in module 12, and I can explain each one |
| Are 87 questions enough? | To see large effects, yes. The intervals tell you which conclusions they do not support |
| The questions are yours. Is that not easy? | Yes, that is the main weakness. With a customer, the questions come from their real messages |
| The same model writes and judges? | Yes, and judges are kind to their own family. That is why there is a control group and a check by code next to it |
| How does it grow to a million chunks? | Qdrant on a server with an ANN index, measured against the exact search, and the keywords inside it too (LB-11) |
