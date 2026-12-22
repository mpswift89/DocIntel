---
title: DocIntel, user guide
platform: docintel
audience: User
language: English
order: 41
---
For accounts payable, accounting and operations. DocIntel reads invoices and receipts, as PDF, scans or phone photos, and gives you the data with proof of where it found each value.

## What happens to each document

1. It reads the page, even when the scan is crooked or sideways, or the ticket was photographed on a desk.
2. It extracts supplier, number, dates, amounts and items.
3. It looks for every value on the paper. A value that is not printed there is not accepted.
4. It checks the arithmetic: items, subtotal, tax and total.
5. It decides: **auto approved** or **needs review**.

## Why a document waits for you

| Reason | What happened | What to do |
|---|---|---|
| Missing required field | The number, for example, was not found | Look at the document and type it |
| Value not in the document | Something was read that is not printed | Compare it with the paper |
| Arithmetic does not add up | The items do not match the total | It may be the supplier's mistake: call them |
| Poor scan | Blurry | Ask for another one, or scan at 300 DPI |
| Not an invoice | It was a letter or something else | Reject it |

## Reviewing

Open the original next to the data. Correct what is wrong: dates as 2026-12-31, amounts as 1500.00. Then approve or reject. The system records who decided, when, and what changed.

## Try it without any program

Your administrator can open `http://127.0.0.1:8000/docs` on the server. There you can upload a file and see the complete answer. From the command line:

```sh
docintel extract invoice.pdf
```

## Better results

- Ask for the original PDF. It is faster and more exact than a photo.
- Scan at 300 DPI, flat, without shadows.
- One document per file.

## What it cannot know

It proves that a value is on the paper and that the sums are right. It does not know whether you ordered the goods, whether the supplier exists, or whether somebody already paid. Those controls stay with you, and some can be added: [DI-05](case:DI-05), [DI-06](case:DI-06) and [DI-07](case:DI-07).
