---
id: policy-taxes
title: How duties are computed (arancel, ISC, ITBIS)
tags: [taxes, valuation]
---
# Duty computation for dutiable packages (synthetic model)

For each invoice line, the **taxable base** is the line's customs value plus its prorated share of the
courier freight charge.

1. **Arancel** = base × category rate (0%, 8%, 14% or 20% depending on the HS category).
2. **ISC** (selective consumption tax) = (base + arancel) × ISC rate — only perfumes, jewelry, alcohol
   and tobacco carry ISC in this rule set.
3. **ITBIS** = (base + arancel + ISC) × 18%, unless the category is ITBIS-exempt (books, medications).

Courier services (freight, fuel surcharge, handling, insurance) carry 18% ITBIS on the courier's own
invoice. Totals are shown in USD and in DOP at the tenant's rate card exchange rate.
