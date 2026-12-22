# Demo for a Dominican courier

About 10 minutes. Every document is invented: couriers, people, RNC, cédulas and e-NCF. The ticket has the layout that
couriers really print.

## Before the client arrives

```bash
uv run docintel --provider ollama doctor      # Tesseract and the local model are ready
make demo-data                                # 100 courier invoices in data/courier/
uv run docintel --provider ollama extract data/courier/courier_001_digital.pdf   # loads the model: the first call is slow
```

Open `data/courier/` in Finder, so the client sees each document before the computer reads it.

## The story

Run each one with `uv run docintel --provider ollama extract data/courier/<file>`.

| # | File | What happens | What to say |
|---|---|---|---|
| 1 | `courier_001_digital.pdf` | Approved | «Una factura normal: la lee, comprueba que cuadra y la aprueba sola.» |
| 2 | `courier_006_photo.jpg` | A dark, tilted phone photo. Approved | «Así llegan de verdad, por WhatsApp.» |
| 3 | `courier_002_scan.pdf` | Two packages, 12 charges, scanned sideways. Approved | «Lee cada cargo con su ITBIS, no solo el total.» |
| 4 | `courier_010_error.pdf` | **Total is RD$100 too high.** To a person | «Se ve perfecta, pero le cobran cien pesos de más. Dice exactamente cuál suma no cuadra.» |
| 5 | `courier_040_error.pdf` | **ITBIS is RD$18 too high.** To a person | «Esto es lo que la DGII le rechaza en el 606.» |
| 6 | `courier_070_error.pdf` | No invoice number. To a person | «Si falta algo, pregunta. Nunca inventa.» |

Finish with the point that matters to the buyer: it is not that it reads everything, it is that **it knows when it did
not**. Then show the list of values with the line where each one was found.

## Be honest about

- The accuracy figures come from invented documents. Offer a pilot with 100 of the client's own invoices, with
  permission, before any promise.
- Nothing leaves the computer with `--provider ollama`. With `--provider anthropic`, the text goes to Anthropic.
- RNC and e-NCF are printed but **not extracted yet**. Integrator Desk cases DI-02 and DI-03 add them, step by step.
- Ñ is read as N until the Spanish Tesseract data is installed (`brew install tesseract-lang`, then
  `DOCINTEL_TESSERACT_LANG=eng+spa`).
- A very soft photo goes to a person, on purpose.

## If something goes wrong

Use `--provider rules`: no model, instant, and correct on the digital PDFs. Photos and scans then go to a person more
often.
