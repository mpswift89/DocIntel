# DGII e-CF and "Formatos de Envío" — implementation notes

These are the facts the CRM's fiscal code is built on. Each one says where it came from.
**Before going to production, re-check against the current DGII documents**, because DGII updates them
(the e-CF format PDF was last revised Oct 2025 and the technical description May 2026).

Legend: **[XSD]** read verbatim from the official XSD · **[PDF]** text extracted from the official PDF ·
**[INFERRED]** our reading, not stated outright · **[OPEN]** still unconfirmed.

Sources (all on dgii.gov.do, read 2026-12-18):
- Documentation hub: `https://dgii.gov.do/cicloContribuyente/facturacion/comprobantesFiscalesElectronicosE-CF/Paginas/documentacionSobreE-CF.aspx`
- XSDs: `…/Documentacin sobre eCF/Documentación Técnica (XSD)/e-CF 31 v.1.0.xsd`, `e-CF 32 v.1.0.xsd`, `e-CF 34 v.1.0.xsd`,
  `RFCE 32 v.1.0.xsd`, `ANECF v.1.0.xsd`, `ACECF v.1.0.xsd`, `Semilla v.1.0.xsd`. They are vendored in `crm_api/dgii/xsd`; every generated document is tested against them.
- PDFs: *Formato Comprobante Fiscal Electrónico (e-CF) V1.0* (Oct 2025), *Firmado de e-CF* (Nov 2023),
  *Descripción Técnica de Facturación Electrónica* (2026), *Norma General 07-2018*, the instructivos for 606 (Feb 2026),
  607 (Dec 2025) and 608 (Jun 2026), and the *Guía informativa sobre los Formatos de Envío de Datos* (May 2026).

## 1. Legal context

- Ley 32-23 and Reglamento 587-24 make e-invoicing mandatory. Large and medium taxpayers already must issue e-CF.
  Small, micro and unclassified taxpayers had until **15 May 2026**, extended once (Aviso 06-26) to **15 Nov 2026**.
  The deadline has therefore passed: a DR courier must invoice with e-CF ("E" series), not B-series NCFs.
- To issue e-CF a company needs its RNC, a **digital certificate for tax procedures** from a DGII-authorized
  certifying entity, and to pass **DGII's certification process** (TesteCF → CerteCF → production). The CRM implements
  the issuer side; the certification itself is a business step (see `docs/crm/RUNBOOK.md`).

## 2. e-NCF

- 13 characters: `E` + 2-digit type + 10-digit sequence, e.g. `E310000000001` **[XSD/PDF]**.
- Types: 31 Crédito Fiscal · 32 Consumo · 33 Nota de Débito · 34 Nota de Crédito · 41 Compras · 43 Gastos Menores ·
  44 Regímenes Especiales · 45 Gubernamental · 46 Exportaciones · 47 Pagos al Exterior **[XSD]**.
- Sequences are authorized by DGII per type, with an expiry date. E31 must carry `FechaVencimientoSecuencia`;
  E32 and E34 do not **[XSD]**.

## 3. XML structure (root `ECF`, no namespace) [XSD]

Element order matters. `crm_api/dgii/ecf_xml.py` follows it exactly. Summary (full trees in the XSDs):

```
ECF
  Encabezado
    Version = 1.0
    IdDoc: TipoeCF, eNCF, [FechaVencimientoSecuencia: E31 only], [IndicadorNotaCredito: E34 only, required],
           IndicadorEnvioDiferido?, IndicadorMontoGravado?, IndicadorServicioTodoIncluido?, TipoIngresos (E34 optional),
           TipoPago, FechaLimitePago?, TerminoPago?(not E34), TablaFormasPago?(not E34) > FormaDePago{1..7} > FormaPago, MontoPago, …
    Emisor: RNCEmisor, RazonSocialEmisor, NombreComercial?, Sucursal?, DireccionEmisor, Municipio?, Provincia?,
            TablaTelefonoEmisor? > TelefonoEmisor{1..3}, CorreoEmisor?, WebSite?, ActividadEconomica?, … , FechaEmision
    Comprador: E31 requires RNCComprador + RazonSocialComprador; E32 has all children optional (+ IdentificadorExtranjero);
               E34 makes the whole Comprador block optional
    InformacionesAdicionales? (PesoBruto, PesoNeto, CantidadBulto, …), Transporte?
    Totales: MontoGravadoTotal, MontoGravadoI1, MontoGravadoI2, MontoGravadoI3, MontoExento, ITBIS1, ITBIS2, ITBIS3,
             TotalITBIS, TotalITBIS1, TotalITBIS2, TotalITBIS3, MontoImpuestoAdicional, ImpuestosAdicionales?,
             MontoTotal (required), MontoNoFacturable, MontoPeriodo, SaldoAnterior, MontoAvancePago, ValorPagar,
             [E31/E34 only: TotalITBISRetenido, TotalISRRetencion, TotalITBISPercepcion, TotalISRPercepcion]
    OtraMoneda?: TipoMoneda, TipoCambio, MontoGravadoTotalOtraMoneda, MontoGravado1OtraMoneda, MontoGravado2OtraMoneda,
                 MontoGravado3OtraMoneda, MontoExentoOtraMoneda, TotalITBISOtraMoneda, TotalITBIS1OtraMoneda, …, MontoTotalOtraMoneda
  DetallesItems > Item{1..1000 (E34: 10000)}:
    NumeroLinea, TablaCodigosItem?, IndicadorFacturacion, [Retencion?: E31/E34], NombreItem, IndicadorBienoServicio,
    DescripcionItem?, CantidadItem, UnidadMedida?, …, [Mineria?: E32/E34], PrecioUnitarioItem, DescuentoMonto?, …,
    OtraMonedaDetalle? (PrecioOtraMoneda, DescuentoOtraMoneda, RecargoOtraMoneda, MontoItemOtraMoneda), MontoItem
  Subtotales?, DescuentosORecargos?, Paginacion?
  InformacionReferencia (E34 required; else optional): NCFModificado, RNCOtroContribuyente?, FechaNCFModificado,
                                                       CodigoModificacion, RazonModificacion?
  FechaHoraFirma
  <Signature>   (xs:any after FechaHoraFirma)
```

Codes **[XSD]**:
- IndicadorFacturacion: 0 No facturable · 1 ITBIS1 (18%) · 2 ITBIS2 (16%) · 3 ITBIS3 (0%) · 4 Exento
- IndicadorMontoGravado: 0 item amounts exclude ITBIS · 1 include it. The CRM always sends 0.
- TipoIngresos: 01 operaciones (no financieros) · 02 financieros · 03 extraordinarios · 04 arrendamientos ·
  05 venta de activo depreciable · 06 otros
- TipoPago: 1 contado · 2 crédito · 3 gratuito
- FormaPago: 1 efectivo · 2 cheque/transferencia/depósito · 3 tarjeta débito/crédito · 4 venta a crédito ·
  5 bonos/certificados de regalo · 6 permuta · 7 nota de crédito · 8 otras
- IndicadorBienoServicio: 1 bien · 2 servicio
- CodigoModificacion (E34): 1 anula · 2 corrige texto · 3 corrige montos · 4 reemplazo de NCF emitido en contingencia ·
  5 referencia a factura de consumo electrónica
- IndicadorNotaCredito (E34): 0 if issued ≤ 30 days after the modified invoice, 1 if > 30 days

Formats **[XSD]**: dates `dd-MM-yyyy`; FechaHoraFirma `dd-MM-yyyy HH:mm:ss` (24 h); amounts with up to 2 decimals
(PrecioUnitarioItem up to 4); TipoCambio up to 4 decimals; RNC 9 or 11 digits; phone `999-999-9999`.

## 4. Signing [PDF: "Firmado de e-CF"]

An enveloped XMLDSig, appended as the last child of the root:
- CanonicalizationMethod `http://www.w3.org/TR/2001/REC-xml-c14n-20010315` (inclusive C14N, no comments)
- SignatureMethod `http://www.w3.org/2001/04/xmldsig-more#rsa-sha256`
- Reference `URI=""`, Transform `http://www.w3.org/2000/09/xmldsig#enveloped-signature`
- DigestMethod `http://www.w3.org/2001/04/xmlenc#sha256`
- KeyInfo > X509Data > X509Certificate (the signer's certificate)

The same signing is used for the seed (Semilla) during authentication, for RFCE, ANECF and ACECF.

## 5. Web services [PDF: Descripción Técnica]

`{ambiente}` is `testecf` (pre-certification), `certecf` (certification) or `ecf` (production).

| Step | Method + URL | Notes |
|---|---|---|
| Seed | `GET https://ecf.dgii.gov.do/{ambiente}/autenticacion/api/autenticacion/semilla` | Returns XML `SemillaModel{valor, fecha}` |
| Token | `POST …/autenticacion/api/autenticacion/validarsemilla` | multipart field `xml` = signed seed → `{token, expira, expedido}` |
| Send e-CF | `POST https://ecf.dgii.gov.do/{ambiente}/recepcion/api/facturaselectronicas` | `Authorization: bearer {token}`, multipart `xml`; file name `{RNCEmisor}{eNCF}.xml` → `{trackId, error, mensaje}` |
| Status | `GET https://ecf.dgii.gov.do/{ambiente}/consultaresultado/api/consultas/estado?trackid={trackId}` | `{trackId, codigo, estado, rnc, eNCF, secuenciaUtilizada, fechaRecepcion, mensajes[]}` |
| Send RFCE | `POST https://fc.dgii.gov.do/{ambiente}/recepcionfc/api/recepcion/ecf` | E32 **below RD$250,000** goes here (summary only) → `{codigo, estado, mensajes, encf, secuenciaUtilizada}` |
| Other | `consultaestado`, `consultatrackids`, `consultadirectorio`, `anulacionrangos`, `aprobacioncomercial` | under the same host and `{ambiente}` |

Status codes **[PDF]**: 0 No encontrado · 1 Aceptado · 2 Rechazado · 3 En Proceso · 4 Aceptado Condicional
(valid with observations). `secuenciaUtilizada=false` on a rejection means the e-NCF **may be reused**
(certificate, structure or authorization errors); `true` means it is burned.

The reception service does **not** accept E32 below RD$250,000. For those, send the **RFCE** (root `RFCE`: Encabezado with
Version, IdDoc{TipoeCF=32, eNCF, TipoIngresos, TipoPago, TablaFormasPago?}, Emisor{RNCEmisor, RazonSocialEmisor,
FechaEmision}, Comprador (required, its children are optional), Totales{…, MontoTotal, MontoNoFacturable?, MontoPeriodo?}, CodigoSeguridadeCF; then
Signature) **[XSD]**. The full signed E32 is still generated for the customer's printed copy.

## 6. Security code and QR [PDF]

- **CódigoSeguridad** = the first 6 characters of the e-CF's `SignatureValue` **[PDF, wording: "primeros seis (6) dígitos
  del hash generado en el SignatureValue"]**. The RFCE carries the same value in `CodigoSeguridadeCF`.
- QR, version 8, on the printed copy (Representación Impresa):
  - e-CF: `https://ecf.dgii.gov.do/{ambiente}/consultatimbre?rncemisor=…&rnccomprador=…&encf=…&fechaemision=dd-MM-yyyy&montototal=…&fechafirma=dd-MM-yyyy%20HH:mm:ss&codigoseguridad=…`
  - E32 below RD$250,000: `https://fc.dgii.gov.do/{ambiente}/consultatimbrefc?rncemisor=…&encf=…&montototal=…&codigoseguridad=…`

## 7. Formatos de Envío 606 / 607 / 608 [PDF: NG 07-2018 annexes + current instructivos]

- TXT files, **pipe-delimited**. Header line: `CODE|RNC|AAAAMM|record count`. The count excludes the header.
  Dates `AAAAMMDD`; amounts with a decimal point (`1234.50`); empty fields stay empty between pipes.
  The DGII Excel tool names its output `DGII_F_607_{RNC}_{AAAAMM}.TXT`. Files are uploaded in the Oficina Virtual (OFV).
  Deadline: the **15th of the following month** (NG 07-2018).
- **607 (sales), 23 fields:** RNC/Cédula/Pasaporte · Tipo Id (1 RNC, 2 cédula, 3 pasaporte) · NCF · NCF modificado ·
  Tipo de Ingreso (01–06) · Fecha comprobante · Fecha retención · Monto facturado (excl. taxes) · ITBIS facturado ·
  ITBIS retenido por terceros · ITBIS percibido · Retención renta por terceros · ISR percibido · ISC · Otros impuestos/tasas ·
  Propina legal · Efectivo · Cheque/Transferencia/Depósito · Tarjeta · Venta a crédito · Bonos/certificados · Permuta ·
  Otras formas. The payment-form amounts include taxes, and their sum must equal the invoice total.
  Consumer invoices: report in detail only from the threshold upward. The threshold was RD$50,000 in NG 07-2018; the
  current 607 instructivo (Dec 2025) uses **RD$250,000**, which the CRM follows. Below it, the totals go in the OFV
  "Resumen General de Facturas de Consumo" (count and amount), which the CRM report also computes.
- **606 (purchases), 23 fields:** RNC/Cédula · Tipo Id (1/2) · Tipo bienes y servicios (01–11) · NCF (11 or 13 chars) ·
  NCF modificado · Fecha comprobante · Fecha pago · Monto servicios · Monto bienes · Total monto facturado · ITBIS facturado ·
  ITBIS retenido · ITBIS sujeto a proporcionalidad · ITBIS llevado al costo · ITBIS por adelantar · ITBIS percibido ·
  Tipo retención ISR (01–08) · Monto retención renta · ISR percibido · ISC · Otros impuestos · Propina · Forma de pago (01–07).
  e-CF purchases **are** reported in the 606 **[PDF 606 instructivo, Feb 2026]**.
- **608 (voided NCFs):** NCF · Fecha (AAAAMMDD) · Tipo anulación (01 deterioro · 02 errores impresión · 03 impresión
  defectuosa · 04 corrección de la información · 05 cambio de productos · 06 devolución · 07 omisión de productos ·
  08 errores en secuencia · 09 cese de operaciones · 10 pérdida/hurto de talonarios). Header count field is 6 long.
- Code tables: 606 Tipo bienes y servicios 01 personal · 02 trabajos, suministros y servicios · 03 arrendamientos ·
  04 activos fijos · 05 representación · 06 otras deducciones · 07 financieros · 08 extraordinarios · 09 costo de venta ·
  10 adquisición de activos · 11 seguros. Forma de pago 01 efectivo · 02 cheque/transferencia/depósito · 03 tarjeta ·
  04 crédito · 05 permuta · 06 notas de crédito · 07 mixto. Retención ISR 01 alquileres · 02 honorarios · 03 otras rentas ·
  04 rentas presuntas · 05 intereses a personas jurídicas · 06 intereses a personas físicas · 07 proveedores del Estado ·
  08 juegos telefónicos.

## 8. Open questions (verify with DGII or an accountant before go-live)

- **[OPEN]** Whether e-CF **sales** must still be listed line by line in the 607. DGII already receives every e-CF;
  the 606 instructivo says e-CF purchases are reported, and the 607 instructivo is silent. The CRM includes e-CF sales by
  default, and `Company.include_ecf_in_607` turns that off.
- **[OPEN]** How customs duties the courier collects on the customer's behalf should appear on the e-CF. The CRM's
  default bills them as a separate **exempt** line (IndicadorFacturacion 4), outside the ITBIS base. Some couriers
  treat them as a non-billable reimbursement (`MontoNoFacturable`) instead; this is configurable per charge type.
- **[OPEN]** The exact enum lists for TipoMoneda and UnidadMedida. The CRM only uses `USD` and unit 43 (UND). Check
  both against the XSD.
- **[INFERRED]** Placement of `<Signature>` as the last child (after `FechaHoraFirma`). This follows from the XSD's
  trailing `xs:any` and from the signing PDF's examples.
- **[OPEN]** The vendored XSDs (`crm_api/dgii/xsd`) come from two independent public copies, because DGII's site refuses
  automated downloads. Compare them with DGII's current files before certification: `make dgii-xsd-check DIR=…`.
- **[OPEN]** The receiver paths and the ARECF/ACECF exchange (§9) are taken from the XSDs and from several independent
  implementations, not from DGII's own document. Confirm them during certification.

## 9. Receiver services (other issuers → us)

Code: `routers/received.py` (HTTP), `receiver.py` (rules), `dgii/b2b_xml.py` (XML), `trust.py` (certificates).
Base URL to register in DGII's directory: `https://<crm>/ecf/<tenant>` (paths are case-insensitive).

| Call | Request | Answer |
|---|---|---|
| `GET /fe/autenticacion/api/semilla` | | `SemillaModel` XML, valid for a few minutes, usable once |
| `POST /fe/autenticacion/api/validacioncertificado` | multipart `xml`: the signed seed | `{token, expira, expedido}` |
| `POST /fe/recepcion/api/ecf` | Bearer + multipart `xml`: the e-CF | signed **ARECF**: Estado 0 received, 1 not received |
| `POST /fe/aprobacioncomercial/api/ecf` | Bearer + multipart `xml`: an ACECF | acknowledgment |

ARECF reasons (CodigoMotivoNoRecibido) **[XSD]**: 1 specification error · 2 signature error · 3 duplicate delivery ·
4 the buyer RNC is not ours.

- In `ecf` (production) the signer's certificate must be issued by an entity in INDOTEL's trust list
  (`DGII_TRUSTED_CA_FILE`, built by `make indotel-cas`). In the test environments an untrusted signer is accepted and
  noted on the document. Revocation (CRL/OCSP) is **not** checked.
- Approving signs an ACECF, sends it to DGII and to the supplier, and creates the 606 expense. If either is
  unreachable, the decision stands and can be sent again.
