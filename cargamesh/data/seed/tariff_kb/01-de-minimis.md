---
id: policy-de-minimis
title: De minimis exemption for courier shipments
tags: [valuation, taxes, de-minimis]
---
# De minimis exemption (synthetic rule)

Courier shipments whose **customs value is at or below US$200.00** are exempt from arancel (import duty),
ISC and ITBIS. The customs value is the transaction value of the goods in USD: the item prices (or the
invoice subtotal) **minus discounts**, excluding US sales tax and the merchant's shipping charge.

* Above US$200.00 the **whole** value is taxed, not only the excess.
* Non-USD invoices are converted with the rule set's `fx_to_usd` table.
* The exemption is evaluated per package. Several packages for the same client from the same merchant
  inside a 72-hour window that individually stay under the threshold but together exceed it are
  flagged as a possible **split shipment (fraccionamiento)** and require human review.

Exención de mínimis (regla sintética): envíos con valor en aduana ≤ US$200 no pagan arancel, ISC ni ITBIS.
