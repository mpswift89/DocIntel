---
doc_id: api-guide
title: "Shipping API for Online Shops"
doc_type: technical
effective_date: 2026-05-01
---
# Shipping API for Online Shops

## Access
The shipping API needs a business account and a key created in the portal. A key can create labels, ask for prices and read tracking events.

## Limits
Each key can send 60 requests per minute. A request above the limit receives the answer 429 and should wait for the number of seconds in the Retry-After header.

## Webhooks
Events are sent to the address of the shop and signed with a secret. An event that is not accepted is sent again 5 times during 24 hours.

## Test mode
Keys that begin with test_ create labels that are never collected or invoiced.
