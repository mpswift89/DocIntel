---
title: Asistente de soporte, guía de usuario
platform: lab
audience: User
language: Español
order: 50
---
El asistente responde a los clientes de un courier: dónde está su paquete, cuánto deben y cuáles son las reglas. Este proyecto es un **laboratorio**: sirve para aprender, para mostrar y como base de un producto. No tiene inicio de sesión, así que no se debe poner en internet como está.

## Qué puede preguntar

| Pregunta | De dónde sale la respuesta |
|---|---|
| "Where is AWB-9941-SDQ?" | De la base de datos, en ese momento |
| "How much do I owe on INV-2026-0421?" | De la base de datos |
| "How much is the late fee?" | De los documentos de la empresa |
| "Where is my package?" | Pide el código que falta |
| "Write me a poem" | Se niega con cortesía |

Hay dos versiones. La básica funciona sin internet y entiende inglés; el caso [LB-02](case:LB-02) le enseña a reconocer preguntas en español. La **completa** (`make dev-pro`) usa modelos reales, conoce 46 documentos y ya entiende español: pruebe "¿Cuándo vencen mis puntos?".

En la completa verá un paso llamado **rewrite**. Si la primera búsqueda no convence, el asistente escribe la pregunta con otras palabras y busca otra vez, una sola vez.

## La pantalla

- **Chat & trace:** la conversación y, al lado, cada paso que dio para contestar.
- **RAG debugger:** qué encontró en los documentos y en qué orden.
- **Prompt A/B:** dos instrucciones distintas con la misma pregunta.
- **Evals:** la nota del sistema con 34 preguntas de prueba.
- **Fine-tuning:** cuándo vale la pena entrenar un modelo, y cuándo no.

## Cómo leer una respuesta

- Los números entre corchetes, como `[billing-terms#001]`, dicen de qué documento salió. Si no hay fuente, dude.
- **needs human** significa que una persona debe mirarla.
- Si contesta "no tengo esa información", es lo correcto: es mejor que inventar.

## Sus datos

Antes de enviar un mensaje al modelo, el sistema tapa los correos, las tarjetas, las cédulas y los teléfonos. Las cuentas de banco se agregan en el caso [LB-03](case:LB-03).
