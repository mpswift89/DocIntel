---
title: Glossary
platform: 
audience: Everyone
language: English
order: 60
---
The words you will hear from customers, accountants and engineers.

## Courier and customs

| Word | Meaning |
|---|---|
| Casillero | The customer's box number in Miami |
| Guía, HAWB | The courier's own number for one package |
| MAWB | The airline's number for the whole shipment |
| Manifiesto | The list of packages on a flight |
| Prealerta | The customer's notice that a package is coming, with its invoice |
| Peso volumétrico | Weight calculated from the size. The larger of the two is charged |
| DGA | The Dominican customs authority |
| De minimis | The value under which a personal package pays no duties. The project uses US$200 |
| Arancel | Customs duty, a percentage by type of product |

## Taxes

| Word | Meaning |
|---|---|
| DGII | The Dominican tax authority |
| RNC | A company's tax number, 9 digits |
| Cédula | A person's identity number, 11 digits |
| ITBIS | The value-added tax, normally 18% |
| NCF, e-NCF | The fiscal number of an invoice: on paper, or electronic |
| e-CF | An electronic invoice, a signed XML document |
| E31, E32, E34 | Tax credit invoice, consumer invoice, credit note |
| RFCE | The summary sent for small consumer invoices |
| 606, 607, 608 | Monthly reports: purchases, sales, voided numbers |
| Law 172-13 | Dominican law on personal data |

## AI

| Word | Meaning |
|---|---|
| LLM | A language model, such as Claude or Qwen |
| Prompt | The instructions and data sent to the model |
| Token | A piece of a word. Models charge and count by tokens |
| RAG | Search in documents first, then let the model answer with what was found |
| Embedding | A list of numbers that represents a meaning, used to search |
| Chunk | The piece of a document that is found and shown to the model |
| Vector database, Qdrant | A database that finds the closest embeddings, with filters such as date or permission |
| BM25 | Search by exact words. Rare words count more |
| Hybrid search, RRF | Two searches joined by their positions, not by their scores |
| Reranker | A second, more careful ordering of the search results |
| Agentic RAG | The system looks at its own search result and decides to try again |
| Context compression | Sending the model only the sentences that matter |
| Recall@4 | Of the passages needed, how many reached the first four places |
| RAGAS, faithfulness | A tool that asks a model to judge answers. Faithfulness: is each statement in the sources? |
| Confidence interval | The range where the true result probably is. Few questions, wide range |
| Grounding | Checking that an answer is really in the source |
| Hallucination | An invented answer that sounds right |
| Tool, function call | Code the model may ask to run, such as a database query |
| MCP | A standard way to offer tools to models |
| Agent | A model that takes several steps with tools to reach a goal |
| Human in the loop | A person decides the doubtful or important cases |
| Evaluation | A fixed set of cases with correct answers, run after every change |
| Fine-tuning, LoRA | Training a model further with examples. LoRA is the cheap way |
| Prompt injection | Text that tries to give orders to the model |

## Software

| Word | Meaning |
|---|---|
| API | The door through which programs talk to each other |
| Webhook | Our system calls the customer's when something happens |
| Idempotent | Doing it twice has the same result as doing it once |
| Migration | A controlled change to the database |
| Regression | Something that worked and stopped working |
| Tenant | One company inside a system shared by several |
| Audit log | The record of who did what, which cannot be edited |
| MSP | Managed service provider: a company that looks after its customers' systems for a monthly fee |
