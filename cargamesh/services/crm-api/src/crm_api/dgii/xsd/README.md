# DGII e-CF schemas (v1.0)

These are DGII's public schemas. dgii.gov.do refused scripted downloads (HTTP 403) on 2026-12-22, so these copies come from
the public repository `github.com/RouxelDev/dgii-ecf-rd` (`schemas/`). Eight of them (e-CF 31, 32, 34, RFCE, ANECF, ARECF,
ACECF, Semilla) were compared with a second, independent copy (`github.com/deuriib/dgii-ecf`) and are identical apart from
whitespace and comments. The files are unmodified; `ARECF v1.0.xsd` was only renamed to `ARECF v.1.0.xsd`.

**Before going to production**, download the current files by hand from DGII ("Documentación sobre e-CF" → "Documentación
Técnica (XSD)") and compare: `make dgii-xsd-check DIR=~/Downloads/xsd`.

`crm_api/dgii/schemas.py` repairs two publishing errors in memory, because strict XSD compilers reject them:
a leading space in the type name `" IndicadorServicioTodoIncluidoType"` (e-CF 31), and `(?:…)` groups, which XSD regular
expressions do not have (ACECF, RFCE 32).
