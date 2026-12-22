---
title: Start here
platform: 
audience: Everyone
language: English
order: 10
---
This app is your workbench for running an AI integration business. It has three things in one place: your customers and their requests, the guides for the three platforms, and 37 solved cases with the exact code changes.

## The three platforms

| Platform | What it does | Who buys it |
|---|---|---|
| **CargaMesh** | Courier CRM, DGII e-CF invoicing, AI agents that check packages | Couriers |
| **DocIntel** | Reads invoices, proves each value, sends doubtful ones to a person | Banks, cooperatives, accountants, any company with invoices |
| **Support AI Lab** | A customer-support assistant built to be changed and measured | A place to learn, and the base for a chat assistant |

## If you have one hour

1. Read the user guide of one platform. You cannot sell what you cannot show.
2. Open case [CM-02](case:CM-02). It is a real request with a one-line answer, and it shows the whole routine.
3. Press **Create Practice Copy** and solve it yourself before you look at the solution.

## If you have a month

- **Week 1:** the CargaMesh guides, then CM-02, CM-05, CM-06, CM-13 and CM-14.
- **Week 2:** the DocIntel guides, then DI-10, DI-04, DI-05 and DI-01.
- **Week 3:** the Lab guides, then LB-06, LB-01, LB-03 and LB-07. Do two labs from `EXPERIMENTS.md`.
- **Week 4:** one harder case each day: CM-08, CM-10, DI-06, DI-09, DI-12.

To become an AI engineer and not only use one, follow [the course](guide:lab-ai-engineer): twelve modules of about an hour, with the solved cases LB-06 to LB-11 as practice.

One hour a day is enough. Solve, then compare. Reading a solution feels like learning, and it is not.

## How a case works

Each case has the customer's message in their own words, the questions to ask before you say yes, the change, a test, and the message to send back. Every solution was proven by a program before it reached this app:

1. It copies the project to a temporary folder.
2. It adds the case's test and checks that it **fails**.
3. It makes the change and checks that the test **passes**.
4. It runs the project's complete test suite, to see that nothing else broke.

The badge **Proven** shows the date of that check. If you edit a case, the badge goes away until you prove it again.

## The Requests board

Each request moves through five columns: **New → Scoping → Building → Testing → Delivered**. Drag the card, or change the stage in its panel. A request has a checklist, notes, a due date, and a link to the solved case that is most similar. **Copy AI prompt** gives you the instructions to work on it with Claude Code.

## Search and shortcuts

| Keys | What it does |
|---|---|
| ⌘K | Search everything: cases, code, file names, guides, customers, your notes |
| ⌘N | New request |
| ⇧⌘N | New customer |
| ⌘1 to ⌘5 | Go to a section |
| ⌘, | Settings: folders, and removing the fictional data |

## The live state of your code

Each change shows how it compares with your real project folder:

- **Ready:** the original text is there. The change can be made.
- **Already applied:** your project has it.
- **Changed:** someone edited that place. Read it before you follow the case.

The app only **reads** your projects. Practice copies go to `~/AIJOB/practice`, and you can delete them at any time.

## Everything here is fictional

The customers, phone numbers and messages are invented, marked "(demo)", so you can show the app to anybody. Add your real customers with **New customer**. They are saved only on this Mac: make a backup now and then with **File → Export Data**.
