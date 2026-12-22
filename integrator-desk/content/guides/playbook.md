---
title: From request to delivery, a playbook
platform: 
audience: Integrator
language: English
order: 20
---
The routine to use every time a paying customer asks for something. The five columns of the **Requests** board follow it.

## 1. New: write down what they said

Copy the customer's own words. Do not translate them into a solution yet. "El sistema está lento" and "necesito un reporte más rápido" are different jobs.

Classify it before you answer:

| Kind | Example | Who pays |
|---|---|---|
| **Fault** | An invoice shows the wrong total | You, inside support |
| **Adjustment** | Change the fuel surcharge | Usually inside a monthly plan |
| **New feature** | Export the month to Excel | A quote |
| **New project** | Connect with the bank's core system | A proposal, with stages |

Decide those limits with each customer **before** the first request, in the contract.

## 2. Scoping: ask, then promise

Each case has a section called *Ask first*. The questions that save the most trouble:

- What happens today, step by step? Show me.
- Can you send me three real examples, with the private data removed?
- What should happen in the strange case: empty, zero, twice, cancelled?
- Who else uses this? Who loses something with the change?
- How will you know that it works? *Their answer is your test.*

Answer in writing with four lines: what will change, what will **not** change, when, and how much. Wait for a yes.

## 3. Building: small and on a branch

```sh
git switch -c customer/ruta-azul-fuel-9
```

1. Write the test first, with the customer's example. See it fail.
2. Make the smallest change that makes it pass.
3. Prefer a setting to a special case. `if customer == "ruta-azul"` in the code is a debt you pay every month.
4. Keep the change to one subject. Two subjects are two requests.

## 4. Testing: three levels

- **The case's test:** does it do what they asked?
- **The complete suite:** did something else break?
- **Your own hands:** use it like the customer would, in the real app, with their example.

For anything that touches money or taxes, calculate one example by hand and write it in the test.

For AI features, tests are not enough, because the answers vary. Run the evaluation before and after, and compare the numbers: `make evals` in CargaMesh, `docintel eval --gate` in DocIntel, `make eval` in the Lab.

## 5. Delivered: release and tell

1. **Backup** before you touch anything.
2. Release when few people are working. Never on a Friday afternoon, and never between the 10th and the 15th for anything fiscal.
3. Know how to go back. Write the command before you need it.
4. Check with one real operation.
5. Send the message. Each case has an example in Spanish: what changed, one example with numbers, what did not change, and one question.
6. Write down what you learned in the project's notes.

## When the AI is wrong

It will happen. What decides whether you keep the customer is what comes next:

1. Get the exact document, message or package.
2. Add it to the evaluation set **before** you fix anything. Now it can never come back unnoticed.
3. Look for the cause in this order: the data, the rules, the prompt, the model. The model is the last suspect.
4. Tell the customer what happened, in simple words. "La inteligencia artificial se equivocó" is not an explanation.

Never promise 100%. Promise that **doubtful cases go to a person**, and show it.

## Things that need another professional

You are the integrator, not the lawyer or the accountant. Bring one in for:

- anything filed at the DGII: the customer's accountant reviews it
- personal data, Law 172-13 and contracts: a lawyer
- a bank's rules on outsourcing, cloud and cybersecurity: the bank's compliance team
- a penetration test: somebody who did not write the code

Saying "that needs an accountant" makes customers trust you more.

## A monthly service, not only projects

What a mid-size customer will pay for every month, because nobody in their company does it:

- updates, backups, and a restore test
- the evaluation repeated with new documents, and a one-page report
- the certificate's expiry date, the e-NCF ranges and the DGII's changes
- a fixed number of adjustments, and an agreed response time
