---
title: CargaMesh, guía de usuario
platform: cargamesh
audience: User
language: Español
order: 30
---
Para el personal del courier: almacén de Miami, operaciones en RD, caja, servicio al cliente y contabilidad. No hace falta saber de computadoras.

## Entrar

Abra **CargaMesh CRM** en la Mac.

- **En la empresa:** pulse **Conectarse a un servidor de la empresa con usuario…**, escriba la dirección que le dio su administrador, su correo y su contraseña. Después de cinco contraseñas equivocadas, la cuenta se bloquea 15 minutos.
- **Para practicar:** pulse **Iniciar CRM local y entrar**. Son datos inventados, y las facturas van a un simulador, no a la DGII.

Usted solo ve las pantallas que su rol permite. Si le falta una, hable con el administrador.

## El camino de un paquete

| Paso | Pantalla | Quién |
|---|---|---|
| 1. Llega a Miami | **Recepción Miami** | Almacén |
| 2. Se calculan los cargos | **Recepción Miami** o **Paquetes** | Almacén |
| 3. Sale en un vuelo | **Manifiestos y vuelos** | Almacén y operaciones |
| 4. Aduanas y sucursal | **Manifiestos y vuelos**, **Paquetes** | Operaciones RD |
| 5. Se factura y se cobra | **Facturación e-CF** | Caja |
| 6. Se entrega | **Paquetes** | Caja o mensajero |

El cliente ve cada paso en la página de rastreo, con su guía **y** su casillero.

## Recibir un paquete en Miami

1. Abra **Recepción Miami** (⇧⌘N desde cualquier pantalla).
2. Escanee el **Tracking del carrier**. Escriba el peso y las medidas.
3. Busque el cliente por casillero, nombre o cédula. Si no aparece, copie lo que dice la etiqueta en **Texto de la etiqueta**.
4. Escriba la descripción y el valor declarado.
5. Decida si activa **Procesar con CargaMesh**. La inteligencia artificial busca la prealerta, lee la factura, clasifica el producto y propone los cargos.
6. Pulse **Recibir paquete** y luego **Imprimir etiqueta**.

Si no usó la inteligencia artificial, escriba el **Valor aduanal** y pulse **Calcular cargos**.

## Cuando la IA pide ayuda

En **CargaMesh IA** están los casos que esperan a una persona: un producto restringido, un valor que no cuadra o un cobro alto. Lea el motivo, mire la factura y decida:

- **Aprobar**, y si hace falta, cambie el valor aduanal.
- **Rechazar**, con un comentario. Es obligatorio y queda en la auditoría.

La IA propone. La responsabilidad es de quien aprueba.

## Vuelos

1. En **Manifiestos y vuelos**, pulse **Nuevo manifiesto** y complete la aerolínea, el vuelo y la guía aérea master.
2. Agregue los paquetes que están **Listo para enviar**.
3. Con el botón **Marcar: …** el manifiesto avanza, y todos sus paquetes avanzan con él.
4. **Exportar CSV (aduanas)** genera la lista para el agente aduanal.

Un paquete retenido en Aduanas no frena a los demás: ábralo en **Paquetes** y reténgalo solo a él, con su motivo.

## Facturar y cobrar

1. En **Facturación e-CF**, pulse **Nueva factura** y elija el cliente. Aparecen sus paquetes con cargos pendientes.
2. Elija el documento. Una empresa que pide crédito fiscal necesita **E31** y su RNC. Un consumidor lleva **E32**.
3. Revise los montos y pulse **Emitir y enviar a DGII**.
4. Pulse **Registrar pago**, con la forma de pago y la referencia.
5. **Ver / imprimir** muestra la factura con su código QR.

| Estado | Qué significa | Qué hacer |
|---|---|---|
| Aceptada | La DGII la recibió bien | Nada |
| Firmada (sin enviar) | La DGII no respondió | El cliente puede pagar e irse. Pulse **Consultar DGII** más tarde |
| Enviada a DGII | Está en proceso | Espere y consulte |
| Rechazada | Hay un dato mal | Lea el mensaje, corrija el dato, anúlela y facture otra vez |

**Una factura aceptada no se edita ni se borra.** Si el monto está mal, pulse **Nota de crédito**.

## Entregar

En **Paquetes**, busque por guía, tracking o casillero. Pulse **Entregar** y escriba el nombre y la cédula de quien recibe. Si hay balance pendiente, el sistema lo dice.

## Facturas de sus suplidores

En **e-CF recibidos** llegan las facturas electrónicas que le hacen a usted. Apruebe o rechace con un motivo. Al aprobar, se crea el gasto para el 606.

"Aprobado, sin enviar" significa que la respuesta no llegó. Pulse **Reenviar**.

## Fin de mes

En **Contabilidad DGII**, escriba el período (por ejemplo, 202612) y revise 607 Ventas, 606 Compras, 608 Anulados e ITBIS. **Exportar TXT para la DGII** crea el archivo.

**Su contador debe revisarlo antes de enviarlo.** El sistema prepara los números, no presenta la declaración.

## Problemas comunes

| Lo que ve | Qué hacer |
|---|---|
| "no authorized e-NCF range left" al facturar | Se acabó el rango de e-NCF. Pida más a la DGII y agréguelo en **Configuración** |
| No puede entregar un paquete | Mire su estado: tiene que estar en sucursal o en ruta |
| El cliente no aparece | Busque solo el número del casillero, o el teléfono |
| No ve un botón | Su rol no lo permite |
| La app dice que no hay conexión | Mire el internet, y luego la dirección del servidor |
