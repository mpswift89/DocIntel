---
id: policy-invoices
title: Invoice and pre-alert requirements
tags: [invoices, prealert]
---
# Invoices and pre-alertas

Clients pre-alert packages in their casillero portal with the tracking number, the declared value and
the merchant invoice.

* If the invoice value differs from the declared value by more than **10% and US$10**, the invoice
  prevails and the case is flagged `value_discrepancy` for review.
* Packages above de minimis **without an invoice** are held (`no_invoice`) and the client is asked for it.
* Packages at or below de minimis without an invoice may proceed on the declared value.
* An invoice that cannot be read at all is held (`invoice_unreadable`); a partially readable invoice
  (low extraction confidence) is routed to a human.
* Billing totals above **US$500** require approval before the courier invoice (NCF) is issued.
