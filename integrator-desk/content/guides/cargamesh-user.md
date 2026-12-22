---
title: CargaMesh, user guide
platform: cargamesh
audience: User
language: English
order: 31
---
For courier staff: Miami warehouse, Dominican operations, cashiers, customer service and accounting. The app is in Spanish, so button names appear here as you will see them.

## Signing in

Open **CargaMesh CRM** on the Mac.

- **At the company:** choose **Conectarse a un servidor de la empresa con usuario…**, then type the address your administrator gave you, your email and your password. Five wrong passwords lock the account for 15 minutes.
- **To practise:** choose **Iniciar CRM local y entrar**. The data is invented, and invoices go to a simulator, not to the DGII.

You only see the screens your role allows.

## The path of a package

| Step | Screen | Who |
|---|---|---|
| 1. Arrives in Miami | **Recepción Miami** | Warehouse |
| 2. Charges are calculated | **Recepción Miami** or **Paquetes** | Warehouse |
| 3. Leaves on a flight | **Manifiestos y vuelos** | Warehouse and operations |
| 4. Customs and branch | **Manifiestos y vuelos**, **Paquetes** | Dominican operations |
| 5. Invoiced and paid | **Facturación e-CF** | Cashier |
| 6. Delivered | **Paquetes** | Cashier or driver |

Customers follow it on the tracking page, with their guía **and** their casillero.

## Receiving a package in Miami

1. Open **Recepción Miami** (⇧⌘N from anywhere).
2. Scan the carrier's tracking number. Enter weight and size.
3. Find the customer by casillero, name or cédula. Not there? Copy the label into **Texto de la etiqueta**.
4. Enter the description and the declared value.
5. Decide whether to turn on **Procesar con CargaMesh**. The AI finds the pre-alert, reads the store's invoice, classifies the product and proposes the charges.
6. Press **Recibir paquete**, then **Imprimir etiqueta**.

Without the AI, enter the customs value and press **Calcular cargos**.

## When the AI asks for help

**CargaMesh IA** lists the cases that wait for a person: a restricted product, a value that does not add up, or a high charge. Read the reason, look at the invoice, and approve or reject it. A rejection needs a comment, which stays in the audit log.

The AI proposes. The person who approves is responsible.

## Flights

1. **Nuevo manifiesto**: airline, flight and master air waybill.
2. Add the packages that are **Listo para enviar**.
3. **Marcar: …** moves the manifest forward, and all its packages with it.
4. **Exportar CSV (aduanas)** creates the list for the customs agent.

## Invoicing and payment

1. In **Facturación e-CF**, press **Nueva factura** and choose the customer.
2. Choose the document. A company that needs a tax credit gets an **E31** with its RNC. A consumer gets an **E32**.
3. Check the amounts and press **Emitir y enviar a DGII**.
4. Press **Registrar pago**.

| Status | Meaning | What to do |
|---|---|---|
| Aceptada | The DGII has it | Nothing |
| Firmada (sin enviar) | The DGII did not answer | The customer can pay and leave. Press **Consultar DGII** later |
| Enviada a DGII | In process | Wait, then ask again |
| Rechazada | Some data is wrong | Read the message, correct the data, void it and invoice again |

**An accepted invoice is never edited or deleted.** For a wrong amount, use **Nota de crédito**.

## Supplier invoices

**e-CF recibidos** shows the electronic invoices other companies send you. Approve or reject with a reason. Approving creates the expense for the 606.

## Month end

In **Contabilidad DGII**, enter the period (for example, 202612), check the 607, 606, 608 and ITBIS, and export the TXT file. **An accountant must review it before it is filed.**

## Dashboard for operations

The web dashboard follows the AI agents:

| Page | Use it to |
|---|---|
| Operations | See today's numbers and live activity |
| Batches | Process many scans at once |
| Runs | See each step the AI took for one package |
| Approvals | Decide the waiting cases |
| Ops copilot | Ask questions in plain language |
| Evals and System | Check quality and health |
