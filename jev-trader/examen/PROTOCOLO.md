# Protocolo: ¿`jev trend` le gana a comprar y mantener?

Escrito el 25/12/2026, **antes** de calcular ningún resultado de estos exámenes. No se cambia después de ver los
números; cualquier desvío se anota en `RESULTADOS.md`.

## Qué se prueba

La estrategia `trend` tal como corre hoy, sin tocar nada: 9 ventanas (5 a 360 días), objetivo de volatilidad 25 %,
banda 20 %, kill switches de 10 % diario y 30 % desde el máximo. Mismo código que el bot (`run_backtest`), decisión al
cierre y ejecución en la apertura siguiente.

## Qué datos ya estaban usados

- BTC y ETH de 2018 al 22/12/2026: diseño, validación y examen del proyecto. **No sirven como prueba nueva.**
- Los autores del método (Zarattini, Pagani y Barbon) usaron datos hasta mediados de marzo de 2025, con muchas monedas.

## Exámenes

| | Monedas | Período | Qué tan limpio es |
|---|---|---|---|
| **A (principal)** | Las 20 de mayor volumen, sin BTC ni ETH | 01/04/2025 → 23/12/2026 | Ni los autores ni este proyecto lo usaron |
| B | Las 20 de mayor volumen de cada año, sin BTC ni ETH | 2019 → 23/12/2026, año por año | Nuevo para el proyecto; los autores vieron hasta marzo de 2025 |
| C | BTC | 18/07/2011 → 31/07/2017 | Nuevo para el proyecto; anterior a Binance |

Control, no es examen: BTC y ETH desde 2018 y desde 2025, para comprobar que se reproduce el README.

## Reglas fijadas

- **Datos:** velas diarias spot USDT del archivo oficial de Binance (A y B); precio diario de Coin Metrics (C), con
  apertura igual al cierre anterior.
- **Selección sin mirar el futuro:** el día anterior al inicio, las 20 con mayor mediana de volumen en USDT de los
  últimos 30 días, entre las que tienen al menos 361 cierres seguidos. Incluye las que después se deslistaron.
- **Exclusiones:** BTC, ETH, monedas estables, dinero fiat, envueltas o en staking, oro y tokens apalancados.
- **Deslistadas:** un hueco de más de 3 días termina la serie. La posición (de la estrategia y de mantener) se vende al
  último cierre, con costo, y queda en efectivo.
- **Capital:** partes iguales por moneda, sin rebalancear entre monedas, igual que el bot. En B, cuentas nuevas cada
  1 de enero y se encadenan los años.
- **Costo:** 0,15 % por lado; se repite con 0,30 %. En C, 0,50 % (mercado chico) y 1,00 %. Mantener paga su compra.
- **Efectivo:** no rinde nada.

## Contra qué se compara

1. **Plata:** retorno total de la estrategia y de mantener las mismas monedas. Como referencia, también mantener BTC.
2. **Mismo riesgo:** la estrategia está casi siempre en efectivo, así que en una caída "gana" sin tener ninguna ventaja.
   Se mide el **alfa**: lo que rinde por encima de tener siempre la misma fracción fija invertida (regresión de los
   retornos diarios contra mantener), con intervalo del 95 % (bootstrap por bloques de 20 días, 4.000 repeticiones,
   semilla 7).

## Veredicto (lo decide el examen A)

- **Le gana:** rinde más que mantener, gana plata aun con costos dobles y todo el intervalo del alfa es mayor que cero.
- **No le gana:** rinde menos que mantener, o el alfa estimado es cero o negativo.
- **No demostrado:** cualquier otro caso. Con menos de dos años de datos es un resultado probable.

B y C dan contexto: se informan siempre, y no pueden convertir un A fallido en un "le gana". Si rinde más que mantener
sólo porque el mercado cayó, se dice así. Los parámetros no se tocan después de ver los resultados.

## Agregado del 25/12/2026, 03:05 ART, todavía sin haber visto ningún resultado

Meta propuesta en el proyecto: **ganarle a comprar y mantener, después de costos, en 3 períodos distintos que no se
usaron para ajustar.** Los 3 períodos, sin superposición:

1. BTC, 18/07/2011 → 31/07/2017 (examen C, costo 0,50 %).
2. Las 20 de mayor volumen de cada año, 01/01/2019 → 31/03/2025 (examen B cortado donde empieza el A, costo 0,15 %).
3. Las 20 de mayor volumen, 01/04/2025 → 23/12/2026 (examen A, costo 0,15 %).

Un período cuenta como ganado si la estrategia rinde más que mantener **y** el alfa estimado es positivo (si no, sólo
ganó por tener efectivo en una caída). La meta es 3 de 3. El veredicto del examen A no cambia.
