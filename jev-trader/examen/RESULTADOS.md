# Resultados: `jev trend` contra comprar y mantener

Medido el 25/12/2026 siguiendo `PROTOCOLO.md`. Todo es simulación con precios reales.

**No le gana.** Ganó 1 de los 3 períodos fijados (la meta era 3 de 3), y el examen principal da **no demostrado**.

| Período | Estrategia | Mantener | Alfa anual (95 %) | ¿Ganado? |
|---|---:|---:|---:|---|
| 1. BTC, 18/07/2011 → 31/07/2017 (costo 0,50 %) | +1.932 % | +21.383 % | +33,8 % (+16,6 a +51,2) | No |
| 2. 20 monedas por año, 2019 → 31/03/2025 (0,15 %) | +79,9 % | +397,7 % | +5,1 % (+0,5 a +9,8) | No |
| 3. 20 monedas, 01/04/2025 → 23/12/2026 (0,15 %) | +0,8 % | −52,8 % | +1,8 % (−4,3 a +8,1) | Sí |

- **El período ganado es defensivo.** Tuvo invertido en promedio el 7,6 % del capital mientras el mercado caía a la
  mitad. +0,8 % en 21 meses es casi lo mismo que no operar. Con costos dobles da −0,5 %.
- **Es frágil.** Si la señal llega un día tarde, el período 3 pasa de +0,8 % a −2,4 % y el alfa a −0,03 %.
- **Lo que sí hace:** cae mucho menos (7,5 % contra 73,0 % en el período 3; 14,5 % contra 89,9 % en el 2). En los
  períodos 1 y 2 rindió más de lo que explica su poca exposición, pero son años viejos: los autores del método
  conocían 2015 a marzo de 2025, y en 2011-2014 el mercado era diminuto. Después de esa fecha no se distingue de cero.
- **Año por año (examen B, 2019 → 23/12/2026):** +82,2 % contra +168,2 %. Le ganó a mantener sólo en los tres años de
  caída (2022, 2025 y 2026).
- Mantener BTC en el período 3 dio −43,0 %.

## Controles

- **Datos y código:** BTC y ETH desde agosto de 2018 dan +191,5 % y caída máxima de 15,2 % (el README decía +191,6 % y
  15,2 %). Desde 2025, −4,4 % (decía −4,6 %, dos días antes).
- **Segundo cálculo**, escrito aparte sin usar nada de `jev/`: período 3, +0,8 % contra −52,8 %, alfa +1,84 %. Coincide
  en cada año de B con diferencias de hasta 0,1 puntos; en el período 1 da +1.948 % en vez de +1.932 %. Lo hizo el mismo
  autor: no reemplaza una revisión de otro.
- **Variantes del período 3** (informativas, no se elige con ellas): las 10 mayores −0,1 %, las 10 siguientes +1,7 %;
  empezando en junio, agosto o noviembre de 2025, +0,2 %, −1,5 % y −0,4 %.
- **Monedas muertas incluidas:** LUNA entra en 2022 con su caída a cero; MATIC y FTM se venden al deslistarse.

## Límites

- El período 3 tiene 21 meses y una sola fase de mercado, bajista. Un alfa chico no se puede detectar con eso.
- Las monedas se mueven con BTC, y 2025-2026 ya se conocía para BTC y ETH: el período 3 es nuevo en monedas, no del todo
  en clima de mercado.
- En 2019 había sólo 3 monedas con historia suficiente y en 2020, 15. El protocolo pedía 20.
- Seis filas del archivo de Binance estaban dañadas (un cierre fuera de rango y cinco volúmenes base negativos). Se
  corrigieron campos que el examen no usa, antes de correrlo.
- El efectivo no rinde nada y no se cuentan impuestos.
- La meta de 3 períodos se agregó después del protocolo inicial, pero antes de calcular ningún resultado (ver git).
- Los resultados fuera de los exámenes no sirven para reajustar: estos datos ya quedaron usados.

## Repetirlo desde cero

```bash
python examen/descargar.py DATOS        # Binance, sin claves, con checksum
curl -o btc.csv https://raw.githubusercontent.com/coinmetrics/data/f1a36afb962731c387bb03982758ab0103063da5/csv/btc.csv
python -m jev.exam --klines DATOS --coinmetrics-btc btc.csv --json examen/resultados.json   # unos 10 a 15 minutos
```
