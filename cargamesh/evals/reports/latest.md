# CargaMesh eval — profile `local-rules` (inprocess)

Rules `dr-courier-synthetic-2026.12` · 2026-12-22T10:33:40.277644+00:00

| metric | value |
|---|---|
| cases | 50 |
| passed | 50 |
| pass_rate | 1.0 |
| hitl_precision | 1.0 |
| hitl_recall | 1.0 |
| hitl_f1 | 1.0 |
| straight_through_rate | 0.56 |
| latency_p50_ms | 28.1 |
| latency_p95_ms | 38.6 |
| wall_clock_s | 2.37 |
| llm_calls | 148 |
| llm_fallback_rate | 0.0068 |
| llm_cost_usd | 0.0 |
| tool_calls | 484 |

## Checks

| check | passed | accuracy |
|---|---|---|
| billable_lb | 18/18 | 100.0% |
| billing_total_usd | 18/18 | 100.0% |
| carrier | 50/50 | 100.0% |
| categories | 36/36 | 100.0% |
| crm.ready_for_dispatch | 39/39 | 100.0% |
| customs_value_usd | 27/27 | 100.0% |
| de_minimis | 19/19 | 100.0% |
| duties_usd | 18/18 | 100.0% |
| hold_reason | 10/10 | 100.0% |
| outcome | 50/50 | 100.0% |
| review_reasons | 42/42 | 100.0% |
| status | 63/63 | 100.0% |

## Cases

| case | title | result | ms | llm |
|---|---|---|---|---|
| GC01 | Clean Amazon-style apparel under de minimis | ✅ | 140.0 | rules |
| GC02 | Two-category table invoice | ✅ | 33.2 | rules |
| GC03 | USPS tracking + books | ✅ | 31.4 | rules |
| GC04 | FedEx + discount reduces customs value | ✅ | 30.6 | rules |
| GC05 | DHL 10-digit tracking footwear | ✅ | 33.4 | rules |
| GC06 | Messy label 'ATTN ra9xxxx' | ✅ | 32.4 | rules |
| GC07 | Label 'SUITE RA-9xxxx' | ✅ | 32.3 | rules |
| GC08 | Exactly US$200.00 is still de minimis | ✅ | 30.4 | rules |
| GC09 | US$200.01 is dutiable (whole value taxed) | ✅ | 27.8 | rules |
| GC10 | Dutiable electronics 8% arancel | ✅ | 30.5 | rules |
| GC11 | Laptop: 0% arancel, ITBIS only, insurance | ✅ | 28.0 | rules |
| GC12 | Books above de minimis: exempt from arancel and ITBIS | ✅ | 27.6 | rules |
| GC13 | Perfume: arancel + ISC + ITBIS | ✅ | 25.6 | rules |
| GC14 | Volumetric weight beats actual weight | ✅ | 27.1 | rules |
| GC15 | Coral Cargo rate card (divisor 139, 2% insurance) | ✅ | 26.3 | rules |
| GC16 | Ámbar Box rate card (no insurance) | ✅ | 26.0 | rules |
| GC17 | EUR invoice converted under de minimis | ✅ | 27.0 | rules |
| GC18 | EUR invoice that crosses de minimis after FX | ✅ | 23.8 | rules |
| GC19 | OCR invoice with decimal commas and T0TAL | ✅ | 28.0 | rules |
| GC20 | OCR thousands separator 1.234,56 | ✅ | 27.8 | rules |
| GC21 | Split-line receipt (item / qty-price on next line) | ✅ | 29.4 | rules |
| GC22 | Customs value excludes US sales tax and shipping | ✅ | 28.3 | rules |
| GC23 | Ambiguous '3 x item $24' resolved by subtotal | ✅ | 26.9 | rules |
| GC24 | Coupon on its own negative line | ✅ | 29.5 | rules |
| GC25 | No casillero on the label | ✅ | 15.8 |  |
| GC26 | Casillero that does not exist | ✅ | 12.8 |  |
| GC27 | No pre-alert and no invoice | ✅ | 16.2 | rules |
| GC28 | Pre-alert without invoice, declared ≤ de minimis → proceed | ✅ | 29.7 | rules |
| GC29 | Pre-alert without invoice, declared above de minimis → hold | ✅ | 15.7 | rules |
| GC30 | Unreadable invoice scan | ✅ | 17.0 | rules |
| GC31 | Prohibited: ammunition | ✅ | 16.7 | rules |
| GC32 | Prohibited item hidden in a mixed order | ✅ | 17.7 | rules |
| GC33 | Invalid scan (zero weight) | ✅ | 4.1 |  |
| GC34 | Duplicate scan of an already-billed package | ✅ | 8.8 |  |
| GC35 | Supplements are restricted → approve | ✅ | 33.4 | rules |
| GC36 | Power bank restricted → reviewer rejects | ✅ | 27.9 | rules |
| GC37 | Medications restricted (ITBIS exempt) | ✅ | 35.8 | rules |
| GC38 | Drone restricted | ✅ | 36.0 | rules |
| GC39 | Commercial quantity: 12 identical shirts | ✅ | 34.8 | rules |
| GC40 | Customs value above US$2,000 is commercial | ✅ | 29.2 | rules |
| GC41 | High-value bill (65in TV) needs approval | ✅ | 31.6 | rules |
| GC42 | Invoice > declared (under-declared pre-alert) | ✅ | 90.4 | rules |
| GC43 | Reviewer overrides the customs value | ✅ | 38.6 | rules |
| GC44 | Totals-only invoice → low extraction confidence | ✅ | 34.2 | rules |
| GC45 | Vague line item → low classification confidence | ✅ | 32.5 | rules |
| GC46 | Split shipment (fraccionamiento) same merchant 48h | ✅ | 32.1 | rules |
| GC47 | Related package from a different merchant is not a split | ✅ | 25.6 | rules |
| GC48 | Related package older than 72h is not a split | ✅ | 25.0 | rules |
| GC49 | Restricted AND under-declared (multiple reasons) | ✅ | 30.3 | rules |
| GC50 | Pre-alert filed by another client is ignored → no invoice | ✅ | 13.3 | rules |
