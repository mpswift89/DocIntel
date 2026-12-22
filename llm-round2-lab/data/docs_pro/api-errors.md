---
doc_id: api-errors
title: "Shipping API Error Codes"
doc_type: technical
effective_date: 2026-05-01
---
# Shipping API Error Codes

## Address errors
- ERR-4011 means that the province does not match the municipality of the delivery address.
- ERR-4012 means that the phone number of the recipient is missing or has fewer than 10 digits.
- ERR-4021 means that the address is outside the area of the chosen service.

## Parcel errors
- ERR-4110 means that the declared weight is above the limit of the service.
- ERR-4111 means that the declared value is missing for an international shipment.
- ERR-4121 means that the contents description is too vague, such as "merchandise" or "gift".

## Account errors
- ERR-4210 means that the account has used all of its credit.
- ERR-4220 means that the key was revoked in the portal.
