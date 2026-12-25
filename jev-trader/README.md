# Jev Trader

Bot de trading de criptomonedas **spot** con motores de decisión intercambiables (tendencia diaria, reglas
intradía, y **Jev**, el modelo *System One* de TypeSafe AI) y un **gestor de riesgo estricto que siempre
tiene la última palabra**. Por defecto opera en **paper trading** (dinero simulado) y, si se activa el modo
live, en la **testnet** del exchange.

**Estado (diciembre de 2026).** Lo que hay que correr es `jev trend`, y solo en simulación:

| Estrategia | Evidencia después de costos | Veredicto |
|---|---|---|
| `jev trend`: tendencia diaria en BTC y ETH | 2018-2026: +13,7 % anual, caída máxima 15 %. **2025-2026: −4,6 %** (mantener: −54 %) | **No le gana a mantener** en datos nuevos (1 de 3 períodos, ver abajo) |
| `rules` en 1h | 2020-2026: −0,24 % (BTC) y −0,22 % (ETH) por operación, en más de 1.500 operaciones por par | **Pierde** |
| `hybrid` en 1h (reglas + Jev) | Paper del 01/10 al 22/12/2026: 22 operaciones, 4 ganadoras, −2,3 % | Pierde |
| Pronósticos de Jev en 1h | 1.441 en vivo: no distinguen una compra buena de una mala | **No acierta** |

> **Aviso:** Jev Trader es un proyecto educativo y experimental. **No es asesoramiento financiero** ni promete
> ganancias. Operar criptomonedas puede hacerte perder todo el capital. Si lo usás con dinero real, es
> bajo tu exclusiva responsabilidad.

---

## Qué hace

- **Decide en cada vela cerrada** si comprar, vender o esperar: una vez por día con `jev trend`, o en el
  timeframe que elijas con los motores intradía.
- **Cinco motores de decisión** intercambiables:
  - `trend` (**recomendado**, comando propio `jev trend`): seguimiento de tendencia en velas diarias, varios
    pares, tamaño según la volatilidad. Jev da su pronóstico pero no vota.
  - `hybrid` (el valor por defecto de `jev paper`): las reglas proponen y **Jev confirma**. Sin confirmación
    no hay entrada; las salidas nunca esperan al modelo.
  - `jev`: Jev decide solo, en cada vela, con preguntas tipadas sobre el estado del mercado en JSON.
  - `rules`: tendencia con EMA 9/21/50, MACD y RSI. Es determinista, instantáneo y gratis.
  - `claude` (opcional): Claude Haiku 4.5 recibe un snapshot compacto y responde con *structured
    outputs*. También puede ser el confirmador del híbrido (`JEV_HYBRID_CONFIRMER=claude`).
- **Gestor de riesgo** con la última palabra:
  - dimensiona cada orden por riesgo fijo (el % de equity que se pierde si salta el stop);
  - aplica posición máxima, confianza mínima, cooldown, límite diario de operaciones y kill switches.
- **Salidas protectoras** (stop-loss y take-profit) y **kill switches** (pérdida diaria y drawdown) que
  **no dependen de ningún modelo**.
- **Backtesting sin look-ahead**, con informe HTML autocontenido: equity frente a buy & hold, drawdown y
  operaciones.
- **Journal SQLite**: guarda cada decisión, orden ejecutada (fill), operación, punto de equity y
  evento, y persiste el estado para reanudar después de un reinicio.
- **Mide antes de creer**: `jev evaluate` (¿la estrategia gana después de costos?) y `jev skill` (¿los
  pronósticos de Jev aciertan?).
- **Corre solo**: reintenta ante cortes de red sin perder la vela, reanuda después de un reinicio y `jev
  health` avisa si una sesión se quedó parada.

## Tendencia diaria (`jev trend`)

```bash
jev trend                              # paper: 1.000 USDT simulados, mitad BTC y mitad ETH
jev trend --testnet --capital 1000     # órdenes de prueba en la testnet (necesita sus claves)
jev health                             # ¿está al día? ¿cuánto lleva ganado o perdido?
```

Nueve modelos independientes, uno por ventana (5, 10, 20, 30, 60, 90, 150, 250 y 360 días). Cada uno:

- **compra** cuando el cierre es el máximo de sus últimos N cierres;
- **vende** cuando el cierre cae hasta su stop: el punto medio del canal de N días, que solo puede subir.

```
peso = (modelos comprados / 9) × mínimo(25 % / volatilidad anual de 90 días, 1)
```

La posición se ajusta a ese peso una vez por día (cierre de las 00:00 UTC), y solo si está desviada más de
un 20 %. Los parámetros salen de un trabajo publicado (Zarattini, Pagani y Barbon, 2025, *Catching Crypto
Trends*); no se ajustaron con estos datos. Como todo se recalcula desde los cierres, un reinicio o un día con
la computadora apagada no desvía la estrategia.

### Qué tan buena es

Historia real de Binance, 0,15 % de costo por lado, BTC y ETH en partes iguales (`jev evaluate --engine
trend`):

| Año | Estrategia | Comprar y mantener |
|---|---:|---:|
| 2018 (desde agosto) | −1,6 % | −50,0 % |
| 2019 | +21,9 % | +54,6 % |
| 2020 | +48,6 % | +346,2 % |
| 2021 | +25,0 % | +173,7 % |
| 2022 | −6,6 % | −66,2 % |
| 2023 | +17,9 % | +117,4 % |
| 2024 | +25,0 % | +82,5 % |
| **2025** | **−1,8 %** | **−8,3 %** |
| **2026** (al 21/12) | **−3,2 %** | **−49,1 %** |
| Total | +191,6 % (13,7 % anual), caída máx. 15,2 % | +491,0 %, caída máx. 76,8 % |

- **No pasó su propia prueba.** Antes de mirar 2025-2026 se fijó un criterio: no perder plata en ese período
  ni con costos dobles. Perdió 4,6 % (6,4 % con costos dobles). Protegió el capital en una caída de más de la
  mitad del mercado, pero no ganó.
- Los años hasta 2024 los conocían los autores del trabajo: solo 2025-2026 es una prueba independiente.
- Está invertida en promedio el 16 % del capital. Gana en mercados alcistas largos y pierde de a poco en los
  laterales. En una subida fuerte rinde mucho menos que comprar y mantener.
- Con 1.000 USDT, el promedio histórico son unos 135 USDT por año, con años negativos. **No es un ingreso.**

### Examen con datos nuevos (25/12/2026)

Con reglas escritas antes de mirar ([protocolo](examen/PROTOCOLO.md)) y datos que no se usaron para ajustar
([resultados](examen/RESULTADOS.md)), ganó **1 de 3 períodos**: la meta no se cumplió.

| Período | Estrategia | Mantener |
|---|---:|---:|
| BTC, julio de 2011 a julio de 2017 | +1.932 % | +21.383 % |
| 20 monedas por año, 2019 a marzo de 2025 | +79,9 % | +397,7 % |
| 20 monedas, abril de 2025 a diciembre de 2026 | +0,8 % | −52,8 % |

El que ganó lo ganó por estar casi todo en efectivo durante una caída. Sirve para perder menos, no para ganar más.

### Límites propios

`jev trend` ignora `JEV_TIMEFRAME` y los límites intradía (`JEV_MAX_POSITION_PCT`, etc.), que la romperían.
Usa los suyos: sin tope de posición por debajo del 100 %, kill switch de 10 % diario y 30 % desde el máximo,
bastante más allá de su peor día (−6,1 %) y su peor caída por moneda (−19,5 %) entre 2018 y 2026. Se cambian con
`JEV_TREND_MAX_DRAWDOWN_PCT` y similares. No usa stops intradía: sale en el cierre diario, así que una caída
dentro del día se absorbe entera.

**No tiene modo de dinero real.** `--testnet` siempre va a la testnet, aunque el resto de la configuración
diga otra cosa. Las señales salen del mercado real también ahí: las velas de la testnet tienen mechas que
nunca existieron (10 de los 11 stops que dispararon entre octubre y diciembre de 2026 eran falsos). Por eso la
testnet sirve para probar el envío de órdenes, no para medir ganancias.

## Auditar cualquier estrategia (`jev.audit`)

```bash
python -m jev.audit --prices btc_1d.csv --weights estrategia.csv --trials 20
```

Recibe velas diarias y un CSV `date,weight` (qué fracción de la plata quiere tener invertida después de cada
cierre). No hace falta contar cómo funciona la estrategia. Ejecuta cada cambio en la apertura siguiente, con
costos, y contesta **le gana**, **no le gana** o **no demostrado** contra comprar y mantener. Revisa los trucos
habituales: costos dobles, un solo período bueno, pocos días de suerte, datos del futuro y haber probado muchas
variantes (`--trials`). Si la ventaja se pierde al actuar un día tarde, nunca dice **le gana**: puede venir de datos
del futuro. También dice cuántos años de datos harían falta para demostrar la ventaja.

`python -m jev.classics --btc btc_1d.csv --eth eth_1d.csv` aplica un examen igual de estricto a 10 estrategias de
manual, con parámetros que nadie ajustó.

## ¿Jev acierta? (`jev skill`)

Cada pronóstico queda guardado antes de que se sepa el resultado, así que el journal es un examen limpio del
modelo. `jev skill` lo corrige con las velas que vinieron después:

```bash
jev skill --journal jev_paper_1h.sqlite3
```

Resultado del 22/12/2026, BTC/USDT en 1h, 1.441 pronósticos (136 ventanas independientes de 12 h) en un
mercado bajista:

| | Predijo | Pasó |
|---|---:|---:|
| Toca primero la ganancia | 27 % | 7 % |
| Toca primero el stop | 47 % | 43 % |
| Capacidad de separar compras buenas de malas (AUC; 0,50 = azar) | | 0,48 (0,40 a 0,55) |

Por eso en `jev trend` Jev es un **observador**: responde todos los días y su pronóstico se guarda, pero no
puede comprar, vetar ni vender. Si algún día `jev skill` dice `acierta` con velas diarias, se puede evaluar
darle voto; con una ventana de 12 días hace falta alrededor de un año de datos. `JEV_TREND_SHADOW=none` lo
apaga.

## En la nube (sin tu computadora y sin claves)

```bash
python -m jev.cloud --state /carpeta/que/no/se/borre
```

Es `jev trend` en paper (1.000 USDT simulados) para una máquina que se descarta después de cada corrida.
Baja las velas diarias del archivo público de Binance (el de `data.binance.vision`, verificando su SHA-256),
decide en orden todas las velas pendientes desde el 21/12/2026 y guarda journals y velas en `--state`. No
lee variables de entorno ni `.env`: no puede usar claves ni operar en vivo. El archivo publica cada día unas
horas después del cierre, así que a las 21:20 ART la última vela disponible es la del día anterior; como se
decide solo con los cierres hasta esa vela y se ejecuta a ese cierre más costos, el resultado no depende de
cuándo se corra. No mide la demora ni el precio real de una ejecución (para eso está la testnet). Jev no
participa: no tiene voto y necesita clave.

`estado.txt` dice cuándo fue la última corrida y cómo terminó. Con un archivo ilegible, un día que falta, un
precio más de 3 veces mayor o menor que el cierre anterior o un journal dañado, no decide nada y lo informa
ahí. Las velas guardadas son una copia: si se dañan, se bajan de nuevo. Correr una sola a la vez: si dos
coinciden, la que termina después no guarda nada.

## Dejarlo corriendo solo (macOS)

Un LaunchAgent lo arranca al iniciar sesión y lo levanta si se cae. Guardá esto como
`~/Library/LaunchAgents/com.ejemplo.jevtrader.trend.plist`, con tus rutas:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.ejemplo.jevtrader.trend</string>
  <key>ProgramArguments</key><array>
    <string>/RUTA/jev-trader/.venv/bin/python</string><string>-m</string><string>jev</string><string>trend</string>
  </array>
  <key>WorkingDirectory</key><string>/RUTA/jev-trader</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ThrottleInterval</key><integer>300</integer>
  <key>StandardOutPath</key><string>/RUTA/jev-trader/logs/trend.log</string>
  <key>StandardErrorPath</key><string>/RUTA/jev-trader/logs/trend.log</string>
</dict></plist>
```

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.ejemplo.jevtrader.trend.plist   # arrancar
launchctl bootout gui/$(id -u)/com.ejemplo.jevtrader.trend                                   # detener
```

- Si la computadora está apagada o dormida al cierre del día, la vela se procesa al volver. Probado sobre
  2018-2024, decidir un día tarde baja poco el resultado (Sharpe de 1,37 a 1,27).
- `jev health` sale con código `1` si una sesión está atrasada, si saltó un kill switch o si falló una orden.
  Con `--notify` muestra una notificación de macOS y con `--wait 20` le da 20 minutos para ponerse al día
  después de despertar: sirve para otro LaunchAgent con `StartCalendarInterval` una vez por día.

## Arquitectura

```
  +------------------------------+
  | MarketDataSource             |   ccxt (exchange) | CSV | sintético
  +--------------+---------------+
                 | solo velas CERRADAS, de la más vieja a la más nueva
                 v
  +------------------------------+
  | features.build_snapshot      |   EMA, RSI, MACD, ATR, Bollinger, retornos,
  |  -> MarketSnapshot           |   volatilidad, volumen relativo
  +--------------+---------------+
                 v
  +-----------------------------------------------------------------+
  | TradingEngine.step()  (engine.py; backtest.py reusa las piezas) |
  |                                                                 |
  |  1. Salidas protectoras: stop / take-profit     <- sin modelo   |
  |  2. Marca de equity + kill switch (pérdida      <- sin modelo   |
  |     diaria, drawdown) y cierre forzado                          |
  |  3. Motor: trend | hybrid (reglas + Jev) | jev | rules | claude |
  |        (si falla o se agota el presupuesto -> HOLD)             |
  |  4. RiskManager: aprueba, achica o rechaza      <- última       |
  |                                                    palabra      |
  |  5. Broker: PaperBroker (simulado) | CcxtBroker (real)          |
  |  6. Portfolio (costo, PnL, límites diarios) + Journal (SQLite)  |
  +-----------------------------------------------------------------+
```

| Módulo | Responsabilidad |
|---|---|
| `jev/models.py`, `jev/config.py` | Contratos compartidos (pydantic) y configuración desde el entorno |
| `jev/market/` | Fuentes de datos: `CcxtMarket`, `CsvMarket`, `SyntheticMarket` (regímenes alcista, bajista y lateral) |
| `jev/indicators.py`, `jev/features.py` | Indicadores puros y construcción del `MarketSnapshot` |
| `jev/brain/` | Motores `trend`, `rules`, `claude`, `hybrid` y `jev`, y su fábrica |
| `jev/risk.py`, `jev/portfolio.py` | Gestión de riesgo, kill switches, contabilidad de la posición |
| `jev/execution/` | `PaperBroker` (slippage y comisiones) y `CcxtBroker` (órdenes reales, testnet por defecto) |
| `jev/engine.py` | Bucle en tiempo real (paper y live), uno o varios pares, con reintentos |
| `jev/evaluate.py`, `jev/skill.py`, `jev/health.py` | Ventaja de la estrategia, aciertos de Jev y estado de las sesiones |
| `jev/lock.py`, `jev/secure.py` | Un solo bot por journal; lanzador con claves de 1Password |
| `jev/backtest.py` | Backtester sin look-ahead que reutiliza el mismo riesgo, portfolio y broker simulado |
| `jev/journal.py`, `jev/metrics.py`, `jev/report.py` | Journal, métricas (Sharpe, Sortino, drawdown…) e informe HTML |
| `jev/cloud.py` | La simulación diaria en la nube, sin claves |
| `jev/cli.py` | Línea de comandos |

## Cómo se toma una decisión

Con los motores intradía (`trend` usa los mismos pasos, salvo que propone un **peso** en vez de un stop y el
RiskManager calcula la orden que lleva la posición a ese peso):

1. Llegan solo **velas cerradas**; la vela que todavía se está formando nunca se usa.
2. Se calculan los indicadores sobre una ventana fija de historia (`JEV_HISTORY_CANDLES`, 200 por
   defecto). El backtest usa la misma ventana, así los valores coinciden con los del modo en vivo.
3. Si hay una posición abierta, primero se revisan **stop-loss y take-profit** en todas las velas nuevas.
   Si alguno se tocó, se cierra la posición y en esa vela no se consulta al motor.
4. Se marca la equity y se evalúa el **kill switch**. Si salta y `JEV_FLATTEN_ON_KILL=true`, se cierra la
   posición. Si el trading queda detenido y no hay posición, no se consulta al motor.
5. El motor propone una acción: `BUY`, `SELL` o `HOLD`.
6. El **RiskManager** decide:
   - **BUY**: tamaño = mínimo entre riesgo por operación / distancia al stop, posición máxima, tamaño
     sugerido por el motor y efectivo disponible. Rechaza la compra si hay un kill switch activo, si ya
     hay posición, si la confianza es baja, si se alcanzó el límite diario, si está en cooldown o si la
     orden queda por debajo del mínimo.
   - **SELL**: reducir riesgo se permite incluso con el trading detenido; solo exige la mitad de la
     confianza mínima.
7. El broker ejecuta la orden a mercado. El portfolio registra el fill y el journal guarda todo.

## El cerebro: Jev

[Jev](https://en.wikipedia.org/wiki/Jev_(AI_model)) es el modelo *System One* de
[TypeSafe AI](https://typesafe.ai), lanzado en septiembre de 2026 (acceso anticipado con lista de espera).
**No genera texto**: recibe un estado en JSON y responde preguntas tipadas con probabilidades calibradas,
en una sola pasada (~70-500 ms). Encaja con el trading: una decisión es **una sola llamada** a
`system_one` con todas las preguntas juntas: el estado se envía una vez y hay un solo viaje de red (cada
pregunta suma algunos tokens de entrada; ver [Costo por decisión](#costo-por-decisión)).

**Estado que recibe** (solo números, nunca texto externo): precio, indicadores (EMAs, RSI, MACD, ATR,
Bollinger, retornos, volatilidad, volumen relativo), últimos 20 cierres, estado de la posición y el costo
de ida y vuelta (comisión + slippage).

**Preguntas por decisión:**

Antes de preguntar, el bot fija los niveles en código: stop = 2× ATR % (acotado a 0,3-10 %; 2 % si no hay
ATR) y take-profit = 2× el stop. Las preguntas incluyen esos **precios concretos** y el costo de ida y vuelta.

| Situación | Pregunta | Tipo | Se usa para |
|---|---|---|---|
| Sin posición | `action`: ¿BUY o HOLD, con este stop, este TP y estos costos? | Choice | acción; confianza = `p(BUY)` |
| Sin posición | `tp_first`: ¿el precio toca el TP antes que el stop en las próximas 12 velas? | Noul (probabilidad) | valor esperado |
| Sin posición | `stop_first`: ¿toca el stop antes que el TP en las próximas 12 velas? | Noul (probabilidad) | valor esperado |
| Sin posición | `size`: setup débil … excepcional | Score (0-3) | tamaño = 25-100 % de la posición máxima |
| Con posición | `action`: ¿SELL o HOLD? | Choice | salida anticipada; confianza = `p(SELL)` |

Una compra necesita que Jev elija BUY **y** que el valor esperado después de costos sea positivo:

```
EV = p(tp_first) × TP % − p(stop_first) × stop % − costo ida y vuelta %  > 0
```

Si no, la decisión es HOLD y el razonamiento lo dice (`BUY vetoed, no edge after costs`). El gestor de
riesgo recibe la propuesta y **solo puede achicarla o rechazarla**.

### Qué respondió Jev con datos reales (octubre de 2026)

Prueba con BTC/USDT de Binance posterior al lanzamiento de Jev (sin contaminación de entrenamiento):

- **Es coherente**: con tendencia bajista `p(BUY)` ≈ 0,02; con tendencia alcista, 0,3-0,8.
- **Para 2:1 ve una caminata aleatoria**: `p(tp_first)` ≈ 0,25 y `p(stop_first)` ≈ 0,35-0,45.
- **En 5m no opera**: el TP (~0,6 %) apenas duplica el costo de ida y vuelta (0,3 %), así que el EV
  siempre da negativo. En 800 velas de 5m hizo 0 compras.
- **En 1h opera poco**: en 500 velas (≈21 días) hizo 7 operaciones con −0,5 % (`jev`) y −0,4 %
  (`hybrid`), contra −1,5 % de `rules` y +10,4 % de buy & hold. La muestra es chica y no prueba nada.
- Una versión anterior preguntaba "¿el TP sale antes que el stop?" **sin decir dónde estaban**. Jev
  respondía ~0,4 en cualquier mercado, y como la confianza era `min(p(BUY), esa respuesta)`, nunca llegaba
  a 0,6: el bot no podía abrir posiciones.

Para hacer paper trading con Jev conviene `JEV_TIMEFRAME=1h`. Después de casi tres meses en vivo, el
resultado fue negativo: ver [¿Jev acierta?](#jev-acierta-jev-skill).

### Por qué híbrido por defecto

- Las reglas evalúan cada vela en microsegundos y sin costo, y sirven de filtro de tendencia.
- En `hybrid`, Jev **confirma cada entrada** que proponen las reglas: sin confirmación no se compra. Se
  opera con el stop y el take-profit que evaluó Jev (con Claude como confirmador, el stop más ajustado de
  los dos).
- Como Jev es rápido y casi gratis, el heartbeat automático lo consulta **en cada vela**: puede sugerir una
  salida anticipada o una entrada si el filtro de tendencia no es bajista. Con Claude como confirmador
  (`JEV_HYBRID_CONFIRMER=claude`) el heartbeat pasa a 12 velas.
- **Salir nunca espera al modelo**: si las reglas dicen SELL se vende; stops, take-profits y kill switches
  no pasan por ningún modelo.
- Si el modelo falla (sin clave, timeout, rate limit, respuesta inválida o presupuesto agotado), la
  decisión es **HOLD**. Los reintentos son acotados (espera máxima 1 s, sin respetar un `Retry-After`
  largo), así que una decisión nunca frena el bucle. Timeout por defecto: 3 s para Jev, 8 s para Claude.

### Costo por decisión

Jev cobra **~US$0,042 por millón de tokens de entrada**; la salida es gratis. Medido con la API real
(octubre de 2026, BTC/USDT): una consulta sin posición (estado + 4 preguntas) usa **~1.250 tokens** y una
con posición (1 pregunta) **~900**. La latencia fue de 250-330 ms.

```
sin posición: 1.250 × 0,042 / 1.000.000 ≈ US$0,000053
con posición:   900 × 0,042 / 1.000.000 ≈ US$0,000038
```

Con velas de 5 minutos hay 288 velas por día (con 1h, 24):

| Modo | Llamadas/día | Costo/día aprox. |
|---|---|---|
| `rules` | 0 | US$0 |
| `hybrid` / `jev` | hasta 288 (una por vela) | **~US$0,015** (~US$0,45/mes); con 1h, ~US$0,04/mes |
| `claude` (Haiku 4.5, US$1 / US$5 por millón) | 288 | ~US$0,43 (~US$13/mes) |

Los precios pueden cambiar: ajustalos con `JEV_PRICE_PER_MTOK_INPUT`. `JEV_MAX_AI_COST_USD_PER_DAY`
(US$1 por defecto) corta las llamadas al alcanzar el tope diario y el bot sigue con HOLD. En backtests con
un modelo, `jev backtest` estima el costo antes de empezar y pide `--yes` si el peor caso supera US$1;
`--max-ai-calls` (200 por defecto) pasa al motor de reglas al llegar al tope.

> Jev Trader es un proyecto independiente: **no está afiliado** con TypeSafe AI ni con Anthropic.

## Inicio rápido

Requisitos: Python 3.10 o superior.

```bash
cd jev-trader
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env          # completá lo que necesites; .env nunca se sube al repo

# 0) Chequeo previo, solo lectura: claves, conexión a Jev (sin gastar tokens) y datos del exchange
jev doctor

# 1) Backtest offline con datos sintéticos y el motor de reglas (sin claves, sin red)
jev backtest --source synthetic --engine rules
#    -> imprime el resumen y escribe reports/backtest.html

# 2) Una decisión rápida de demostración (no envía órdenes)
jev decide --synthetic                    # híbrido: reglas + Jev (sin clave, Jev responde HOLD)
jev decide --synthetic --engine jev       # solo Jev
jev decide --synthetic --engine rules

# 3) Paper trading
jev trend                                                          # recomendado: tendencia diaria, BTC y ETH
jev paper --synthetic --fast --max-iterations 200 --engine rules   # simulación offline acelerada
jev paper                                                          # precios reales, dinero simulado
JEV_TIMEFRAME=1h jev paper --journal jev_paper_1h.sqlite3          # reglas + Jev en 1h (perdió, ver arriba)

# 4) Estado, journal e informe del forward test
jev health                                  # sesiones de `jev trend`
jev status
jev report --journal jev_paper_1h.sqlite3   # -> reports/forward-jev_paper_1h.html
```

Para usar Jev, pedí acceso en [typesafe.ai](https://typesafe.ai) y poné `TYPESAFE_API_KEY` en `.env`.
Para Claude (opcional), `ANTHROPIC_API_KEY`. Sin clave el bot funciona igual: cada consulta al modelo
devuelve HOLD y la CLI lo avisa.

### Testnet de Binance (modo live sin dinero real)

1. Creá claves en la *Spot Test Network* de Binance (`testnet.binance.vision`).
2. En `.env`, configurá `JEV_MODE=live`, `JEV_USE_TESTNET=true`, `JEV_API_KEY=...` y `JEV_API_SECRET=...`.
3. Ejecutá `jev live`. Se muestra un banner con la red (TESTNET) y el bot opera con fondos de prueba.

### Claves en 1Password

El lanzador opcional evita guardar claves reales en archivos. Usa `op run` y recibe el acceso a
1Password desde el Llavero de macOS: servicio `codex-1password-service`, cuenta `leonardo-codex`.
Verifica una cuenta de servicio llamada `Codex lectura` y acceso a una sola bóveda, `Codex`.
La cuenta debe tener únicamente lectura, configurada en 1Password. El lanzador no crea ni modifica
cuentas, bóvedas o ítems, y no muestra los errores internos del proveedor.

Preparación de una sola vez:

1. Guardar las claves en un ítem `Jev Trader` de la bóveda `Codex`, con campos `TYPESAFE_API_KEY`,
   `JEV_API_KEY` y `JEV_API_SECRET`. Estas son las referencias **propuestas** por los ejemplos: hay que
   verificar que el ítem y los campos existan antes de usarlas. Las dos últimas claves son de Spot Testnet.
2. Crear los archivos locales copiando `.env.1password.example` a `.env.1password` y
   `.env.testnet.1password.example` a `.env.testnet.1password`. Sólo contienen referencias `op://`, nunca
   claves reales. Ambos archivos locales quedan excluidos de Git. El `.env` anterior no se lee ni se reemplaza.
3. Completar el acceso de la cuenta de servicio y su token en el Llavero por un canal protegido.
   No poner el token en los archivos, argumentos, logs o historial de terminal.

```bash
.venv/bin/python -m jev.secure doctor
.venv/bin/python -m jev.secure trend                          # tendencia diaria, paper
.venv/bin/python -m jev.secure trend-testnet --capital 1000   # tendencia diaria, TESTNET
.venv/bin/python -m jev.secure paper
.venv/bin/python -m jev.secure live       # TESTNET; termina después de una iteración
```

Paper/trend/doctor sólo cargan la clave de TypeSafe; live y trend-testnet cargan además las dos claves de
Binance testnet.
El token de la cuenta de servicio sólo se entrega a `op`: se elimina del entorno antes de arrancar el bot.
El lanzador fuerza el motor (`trend` en los dos comandos de tendencia, híbrido con Jev en el resto), y los
modos de testnet siempre fuerzan `JEV_MODE=live`,
`JEV_USE_TESTNET=true` y una confirmación de dinero real vacía. No permite mainnet ni flags de depuración.
La prueba live usa su propio journal `jev_testnet.sqlite3` y un capital máximo inicial de prueba de
100 USDT en el ejemplo. Con `--max-iterations N` se puede acotar la duración de paper o live.

Si falta `op`, el token del Llavero, las referencias o la cuenta prevista, no arranca. Las pruebas de
esta integración son offline: prueban las barreras de acceso con datos sintéticos, sin leer claves reales.
La configuración externa de 1Password y la primera conexión real deben verificarse por separado.

## Cargar dinero (modo live)

El bot **no deposita ni retira nada**: opera con el saldo que haya en tu cuenta del exchange, y las claves
de API no deben tener permiso de retiro.

1. **Probá primero sin dinero real**: `jev paper` (simulado) y después la testnet (arriba). La testnet usa
   fondos de prueba y claves propias de `testnet.binance.vision`; las claves de tu cuenta real no sirven ahí.
2. **Depositá en el exchange** (por ejemplo Binance) con los medios que ofrezca en tu país y convertí a la
   moneda *quote* del par (USDT para `BTC/USDT`).
3. **Poné solo lo que querés arriesgar al alcance del bot.** En live el bot usa **todo el USDT libre de la
   cuenta** para calcular el tamaño de cada orden (1 % de riesgo, posición máxima 25 %…). Dos formas de
   limitarlo, combinables:
   - una **subcuenta dedicada** con solo ese monto (lo más seguro);
   - `JEV_LIVE_MAX_CAPITAL=200`: el bot opera como máximo con 200 USDT más su PnL realizado, aunque la
     cuenta tenga más.
4. Configurá `.env` para mainnet (`JEV_MODE=live`, `JEV_USE_TESTNET=false`,
   `JEV_LIVE_CONFIRM=YES_I_ACCEPT_REAL_MONEY_RISK`, claves) y ejecutá `jev live`: pide escribir el símbolo
   para confirmar.

Depósitos, retiros y compras o ventas manuales con el bot andando se detectan como **movimientos externos**
(evento `external_flow` en el journal): no cuentan como ganancia ni pérdida, así que no disparan el kill
switch ni esconden una pérdida real. Las monedas que el bot no compró (por ejemplo, el saldo inicial de la
testnet) no las gestiona ni les pone stop, y `jev live` lo avisa al arrancar.

## Modelo de seguridad

- **Paper por defecto** (`JEV_MODE=paper`). `paper`, `decide`, `download` y `backtest` nunca envían
  órdenes y solo leen datos públicos, sin claves.
- **Testnet por defecto** (`JEV_USE_TESTNET=true`) cuando se activa el modo live.
- **Dinero real requiere tres opt-ins explícitos**: `JEV_MODE=live`, `JEV_USE_TESTNET=false` y
  `JEV_LIVE_CONFIRM=YES_I_ACCEPT_REAL_MONEY_RISK`. Además, `jev live` pide escribir el símbolo exacto para
  confirmar; solo se puede omitir con `--yes` **y** `JEV_LIVE_CONFIRM` configurado. Recién después de esas
  comprobaciones se crea el broker con `allow_mainnet=True`.
- **Claves de API**:
  - **sin permiso de retiro**;
  - con **whitelist de IP**;
  - solo con permiso de trading spot.
  - Jev Trader nunca imprime ni guarda las claves: el journal redacta los campos sensibles y los logs
    (incluso con `-vv`) reemplazan las claves por `***`.
- **Capital en live**: todo el saldo libre de la moneda quote, o como máximo `JEV_LIVE_MAX_CAPITAL` (ver
  [Cargar dinero](#cargar-dinero-modo-live)).
- **Kill switches** (miden solo el PnL de trading: depósitos y retiros no cuentan):
  - pérdida diaria (`JEV_MAX_DAILY_LOSS_PCT`), medida desde la última equity del día UTC anterior (también
    funciona con velas de 1d): bloquea nuevas entradas hasta el próximo día UTC;
  - drawdown desde el pico (`JEV_MAX_DRAWDOWN_PCT`): bloquea hasta un reset manual con
    `jev status --reset-halt`.
  - Con `JEV_FLATTEN_ON_KILL=true` también se cierra la posición. El estado de halt se persiste, así que
    reiniciar no lo borra.
- **Cooldown** tras cada salida (`JEV_COOLDOWN_CANDLES`), **límite diario de operaciones** y **posición
  máxima** (`JEV_MAX_POSITION_PCT`).
- **El modelo solo puede achicar**: su `size_pct` es un tope adicional. Nunca supera el tamaño que calcula el
  riesgo, y los stops se recortan a `[JEV_MIN_STOP_PCT, JEV_MAX_STOP_PCT]`.
- **Salidas protectoras sin modelo**: stop-loss y take-profit se evalúan antes de consultar a cualquier motor.
- **Fallo del modelo = HOLD**, con presupuesto diario en USD.
- **Estado incierto de una orden**: si el exchange no confirma si una orden se ejecutó, o el proceso se cortó
  mientras la enviaba, Jev Trader bloquea nuevas entradas y lo registra para que una persona lo revise
  (`jev status --reset-halt` lo libera).
- **Datos viejos**: si la última vela cerrada tiene más de un timeframe (+2 min) de antigüedad, no se abren
  posiciones; stops y kill switch se siguen revisando. Stop y take-profit se calculan desde el precio real de
  la compra, no desde el cierre de la vela.
- **Una posición por par**: `jev live` no arranca si otra sesión del mismo exchange y par (con otro
  `JEV_TIMEFRAME`) tiene una posición abierta, para que no quede sin stop.
- **Un solo bot por journal**: un segundo proceso sobre el mismo journal no arranca, así que un reinicio nunca
  duplica órdenes. El bloqueo se libera solo si el proceso muere.
- **Spot, solo largo y sin apalancamiento**: SELL solo reduce una posición existente.

## Configuración

Todo se configura con variables de entorno o con `.env`; las variables del entorno tienen prioridad. Los
flags de la CLI (`--engine`, `--symbol`, `--timeframe`, `--journal`) pisan esos valores. Los booleanos
aceptan `true`/`false` (también `1`/`0`, `yes`/`no`, `on`/`off`, `si`); cualquier otro valor es un error
de configuración, nunca un `false` silencioso.

| Variable | Por defecto | Descripción |
|---|---|---|
| `TYPESAFE_API_KEY` | (vacía) | Clave de TypeSafe AI para Jev. Sin clave, Jev responde HOLD |
| `JEV_ENGINE` | `hybrid` | `hybrid`, `jev`, `rules`, `claude` o `trend` (`jev trend` siempre usa `trend`) |
| `JEV_SYMBOLS` | `BTC/USDT,ETH/USDT` | `jev trend`: pares, con una parte igual del capital cada uno |
| `JEV_TREND_VOL_TARGET_PCT` | `25` | `trend`: volatilidad anual a la que se escala una posición completa |
| `JEV_TREND_SHADOW` | `jev` | `trend`: pedirle a Jev un pronóstico diario sin voto (`none` lo apaga) |
| `JEV_TREND_MAX_DAILY_LOSS_PCT` / `JEV_TREND_MAX_DRAWDOWN_PCT` | `10` / `30` | `trend`: kill switches. Cualquier límite de riesgo admite el prefijo `JEV_TREND_` |
| `JEV_HYBRID_CONFIRMER` | `jev` | Modelo que confirma las entradas del híbrido: `jev` o `claude` |
| `JEV_MODEL` | `jev-latest` | Modelo de Jev |
| `JEV_TIMEOUT_S` | `3` | Timeout por llamada a Jev, en segundos |
| `JEV_MAX_AI_COST_USD_PER_DAY` | `1.0` | Presupuesto diario por motor de IA (0 lo desactiva) |
| `ANTHROPIC_API_KEY` | (vacía) | Clave de Anthropic, solo para el motor `claude` |
| `JEV_CLAUDE_MODEL` | `claude-haiku-4-5` | Modelo de Claude |
| `JEV_EXCHANGE` | `binance` | Id del exchange en ccxt |
| `JEV_SYMBOL` | `BTC/USDT` | Par spot `BASE/QUOTE` |
| `JEV_TIMEFRAME` | `5m` | Timeframe de las velas (`1m`, `5m`, `1h`, `1d`…). Con Jev se recomienda `1h` |
| `JEV_MODE` | `paper` | `paper` o `live` |
| `JEV_USE_TESTNET` | `true` | En modo live: testnet (`true`) o mainnet (`false`) |
| `JEV_LIVE_CONFIRM` | (vacía) | Para mainnet: `YES_I_ACCEPT_REAL_MONEY_RISK` |
| `JEV_API_KEY` / `JEV_API_SECRET` | (vacías) | Claves del exchange (solo modo live) |
| `JEV_PAPER_START_CASH` | `1000` | Capital inicial simulado, en moneda quote |
| `JEV_LIVE_MAX_CAPITAL` | `0` | Live: capital máximo que usa el bot (más su PnL realizado); `0` = todo el saldo libre |
| `JEV_FEE_PCT` | `0.1` | Comisión por lado, en % |
| `JEV_SLIPPAGE_PCT` | `0.05` | Slippage simulado por lado, en % |
| `JEV_RISK_PER_TRADE_PCT` | `1.0` | % de equity que se pierde si salta el stop |
| `JEV_MAX_POSITION_PCT` | `25` | Posición máxima, en % de la equity |
| `JEV_MAX_DAILY_LOSS_PCT` | `3` | Kill switch por pérdida desde el inicio del día UTC |
| `JEV_MAX_DRAWDOWN_PCT` | `10` | Kill switch por caída desde el pico de equity |
| `JEV_MAX_TRADES_PER_DAY` | `10` | Fills por día UTC (compras y ventas) a partir de los cuales no se abren posiciones nuevas |
| `JEV_MIN_CONFIDENCE` | `0.6` | Confianza mínima para comprar (para vender, la mitad) |
| `JEV_COOLDOWN_CANDLES` | `3` | Velas cerradas de espera después de cerrar una posición (igual en backtest y en vivo) |
| `JEV_DEFAULT_STOP_PCT` | `2` | Stop si el motor no propone uno |
| `JEV_DEFAULT_TAKE_PROFIT_PCT` | `4` | Take-profit si el motor no propone uno |
| `JEV_MIN_ORDER_NOTIONAL` | `10` | Tamaño mínimo de orden, en moneda quote |
| `JEV_FLATTEN_ON_KILL` | `true` | Cerrar la posición cuando salta un kill switch |

Variables avanzadas, opcionales:

| Variable | Por defecto | Descripción |
|---|---|---|
| `JEV_AI_MAX_RETRIES` | `1` | Reintentos rápidos del modelo (espera ≤1 s, dentro del timeout) |
| `JEV_PRICE_PER_MTOK_INPUT` | `0.042` | Precio de Jev en US$ por millón de tokens de entrada (para el presupuesto) |
| `JEV_HYBRID_HEARTBEAT_CANDLES` | `0` (auto) | Cada cuántas velas el híbrido consulta al modelo sin setup; auto = 1 con Jev, 12 con Claude |
| `JEV_CLAUDE_TIMEOUT_S` | `8` | Timeout por llamada a Claude, en segundos |
| `JEV_CLAUDE_MAX_TOKENS` | `400` | Tope de tokens de salida de Claude por decisión |
| `JEV_HISTORY_CANDLES` | `200` | Velas de historia por decisión (mínimo 60) |
| `JEV_JOURNAL_PATH` | `jev_journal.sqlite3` | Archivo SQLite del journal |
| `JEV_MIN_STOP_PCT` / `JEV_MAX_STOP_PCT` | `0.3` / `10` | Límites del stop aceptado por el riesgo |

## Comandos

| Comando | Qué hace |
|---|---|
| `jev backtest [--source synthetic\|csv\|exchange] [--csv RUTA] [--candles N] [--seed S] [--engine E] [--max-ai-calls N] [--warmup N] [--report RUTA] [--journal RUTA] [--yes]` | Backtest sin look-ahead. Imprime el resumen y escribe el informe HTML (`reports/backtest.html` por defecto) |
| `jev decide [--synthetic] [--engine E]` | Una decisión de demostración: snapshot, decisión, latencia y costo. **No envía órdenes** |
| `jev paper [--synthetic] [--fast] [--max-iterations N] [--journal RUTA] [--fresh]` | Paper trading en tiempo real: espera cada cierre de vela más 2 s. `--synthetic --fast` simula sin esperas |
| `jev trend [--symbols PARES] [--capital N] [--testnet] [--max-iterations N] [--journal BASE]` | Tendencia diaria en varios pares con un solo proceso y un journal por par (`jev_trend_btcusdt.sqlite3`). Paper, o testnet con `--testnet`; nunca mainnet |
| `jev health [--journal RUTA …] [--notify] [--wait MIN]` | ¿Las sesiones de `jev trend` están al día? Resultado contra comprar y mantener, y problemas. Sale con `1` si hay alguno |
| `jev skill [--journal RUTA …] [--timeframe TF]` | ¿Los pronósticos de Jev aciertan? Compara los del journal con las velas siguientes |
| `jev live [--max-iterations N] [--yes]` | Órdenes reales por ccxt (testnet por defecto). Requiere `JEV_MODE=live` |
| `jev download --since YYYY-MM-DD [--until YYYY-MM-DD] --out RUTA.csv` | Descarga velas históricas públicas a CSV |
| `jev evaluate --csv [PAR=]RUTA … [--engine rules\|trend] [--folds N] [--since YYYY-MM-DD] [--timeframe TF] [--json RUTA]` | ¿La estrategia tiene ventaja después de costos? Velas históricas de uno o varios pares, con veredicto: `pierde`, `no concluyente` o `ventaja` |
| `jev report [--journal RUTA] [--out RUTA.html] [--timeframe TF] [--symbol PAR]` | Informe HTML del forward test (paper o testnet) desde un journal, en **solo lectura**: se puede correr con el bot andando. Descuenta depósitos y retiros, y avisa si la muestra es chica, si hubo pausas o si el journal mezcla sesiones |
| `jev doctor [--offline] [--engine E]` | Chequeo previo de solo lectura: modo, claves (sin mostrarlas), conexión a Jev listando modelos (no gasta tokens) y velas públicas del exchange. Sale con `1` si algo falla |
| `jev status [--journal RUTA] [--limit N] [--reset-halt]` | Resumen del journal, estado guardado y últimas decisiones y eventos |

Todos aceptan `-v` (INFO) o `-vv` (DEBUG), y `--env-file`. También funciona `python -m jev …`. Códigos de
salida: `0` si todo salió bien, `1` si hubo un error en ejecución y `2` si hubo un error de configuración
o de uso.

Cómo funcionan `paper` y `live`:

- Guardan el estado en el journal después de cada vela y lo reanudan al reiniciar: posición, stops, saldo
  simulado, halts y última vela procesada. `--fresh` ignora el estado guardado en `paper`.
- **Ctrl+C** (o SIGTERM) detiene el bot al terminar el paso en curso (una orden en vuelo se registra
  completa) y guarda el estado; un segundo Ctrl+C fuerza la salida. Si el proceso se corta mientras envía
  una orden, al reiniciar se bloquean las entradas hasta revisar el exchange.
- `jev status` suma todas las sesiones del journal (sintético, paper y live); el PnL de cada sesión aparece
  en "Estado guardado". Usá `--journal` distintos para separarlas.

## Backtesting sin look-ahead

- La decisión de la vela *i* ve solo `velas[: i + 1]`, con una ventana acotada, igual que en vivo.
- La orden se ejecuta en la **apertura de la vela *i + 1*** a través del `PaperBroker`, con slippage y
  comisiones.
- Stops y take-profits:
  - se calculan desde el precio real de entrada (apertura con slippage), igual que en vivo;
  - se revisan en cada vela desde la entrada, con su mínimo y su máximo;
  - se ejecutan en el nivel, o en la apertura si la vela abrió más allá del nivel (por debajo del stop o
    por encima del take-profit).
- La equity se marca en cada cierre. Kill switch, cooldown y límites diarios usan los timestamps de las
  velas.
- El backtest usa los mismos `RiskManager`, `Portfolio` y `PaperBroker` que el modo en vivo.
- El informe advierte cuando corresponde:
  - datos sintéticos;
  - **contaminación** si se usa un modelo (Jev o Claude) sobre datos históricos, porque pudo haber visto
    ese período durante el entrenamiento;
  - llamadas al modelo que fallaron;
  - posición abierta al final;
  - muestra demasiado chica.

### Resultado de ejemplo (datos **sintéticos**)

```
jev backtest --source synthetic --engine rules --candles 3000 --report reports/demo.html
```

Corre con la semilla 42, 5 minutos por vela, la configuración por defecto y el motor `rules`. **Los datos
son sintéticos, no de mercado:**

| Métrica | Valor |
|---|---|
| Retorno total | −3,97 % |
| Buy & hold (mismo período) | −10,41 % |
| Máximo drawdown | 4,20 % |
| Operaciones cerradas | 51 (21,6 % ganadoras, profit factor 0,30) |
| Comisiones pagadas | 25,15 USDT sobre 1.000 iniciales |
| Exposición | 16,7 % del tiempo |

La estrategia de reglas **perdió dinero** con esta serie. Perdió menos que buy & hold sobre todo porque
estuvo invertida solo el 16,7 % del tiempo en un mercado que cayó, no porque tenga ventaja. Los datos sintéticos son un paseo aleatorio con regímenes
y **no tienen un edge explotable**: sirven para probar el sistema de punta a punta, no para evaluar la
estrategia. Las comisiones y el slippage (~0,3 % por operación completa) se comen cualquier ventaja
pequeña.

## ¿Tiene ventaja? (`jev evaluate`)

El paper trading junta pocas operaciones por mes: tarda demasiado en decir si la estrategia sirve.
`jev evaluate` responde antes, con velas históricas reales:

```bash
jev download --symbol BTC/USDT --timeframe 1h --since 2025-11-01 --out data/btc_1h.csv
jev download --symbol ETH/USDT --timeframe 1h --since 2025-11-01 --out data/eth_1h.csv
jev evaluate --timeframe 1h --csv BTC/USDT=data/btc_1h.csv --csv ETH/USDT=data/eth_1h.csv
```

- Parte la historia en tramos consecutivos (6 por par) y corre cada uno con una cuenta nueva, por el mismo
  camino que el modo en vivo: gestor de riesgo, comisiones, slippage y ejecución en la apertura siguiente.
- Junta todas las operaciones cerradas y calcula la **operación media después de costos** con un intervalo de
  confianza del 95 % (bootstrap).
- Veredicto:
  - `pierde`: todo el intervalo está por debajo de cero;
  - `ventaja`: todo el intervalo está por encima de cero y la mayoría de los tramos ganó;
  - `no concluyente`: el intervalo incluye el cero, o hay menos de 30 operaciones.
- Solo evalúa motores deterministas. No tienen datos de entrenamiento, así que la historia es una prueba
  justa. Jev y Claude pudieron haber visto ese período: su backtest estaría contaminado.

Resultado con velas de 1h entre enero de 2020 y diciembre de 2026 (14 tramos por par): BTC −0,24 % por
operación (1.655 operaciones, 1 tramo ganador de 14) y ETH −0,22 % (1.589 operaciones, 2 de 14). **Las reglas
intradía pierden** y el motivo principal es el costo: 0,3 % por ida y vuelta.

Con `--engine trend` se juzga la curva diaria completa en vez de la operación media, porque esa estrategia
ajusta una misma posición durante meses:

```bash
jev download --symbol BTC/USDT --timeframe 1d --since 2017-08-01 --out data/btc_1d.csv
jev download --symbol ETH/USDT --timeframe 1d --since 2017-08-01 --out data/eth_1d.csv
jev evaluate --engine trend --csv BTC/USDT=data/btc_1d.csv --csv ETH/USDT=data/eth_1d.csv
jev evaluate --engine trend --since 2025-01-01 --csv BTC/USDT=data/btc_1d.csv --csv ETH/USDT=data/eth_1d.csv
```

Muestra cada año contra comprar y mantener. El veredicto `ventaja` pide que el intervalo del Sharpe esté por
encima de cero y que haya ganado en la mayoría de los años. Con todo el período da `ventaja`; con
`--since 2025-01-01`, lo único que nadie había visto, `no concluyente`.

Límites: si ajustás los parámetros de las reglas mirando estos mismos datos, el resultado deja de ser una
prueba y pasa a ser un ajuste. Pares que se mueven juntos (BTC y ETH) no dan operaciones independientes, así
que el intervalo real es más ancho que el informado. Un veredicto `ventaja` es evidencia de backtest: se
confirma en paper antes de arriesgar plata.

## Tests

```bash
.venv/bin/pytest -q
```

La suite (más de 800 tests) corre **offline** en pocos segundos. Usa fakes para el exchange, el broker y los
clientes de TypeSafe (Jev) y Anthropic, y no hace ninguna llamada de red.

## Limitaciones (honestas)

- **No hay garantía de ganancias.** Las reglas intradía pierden con seis años de datos reales y la tendencia
  diaria no ganó en 2025-2026.
- **Comisiones y slippage** (~0,1 % + 0,05 % por lado por defecto) hacen inviables los movimientos chicos.
- **Los backtests con modelos (Jev o Claude) sobre datos pasados están contaminados**: el modelo pudo haber visto ese
  período durante el entrenamiento, así que el resultado sobreestima el rendimiento real. La evaluación
  honesta es paper trading hacia adelante.
- **Los datos sintéticos no son el mercado real.**
- **El modelo de ejecución es simple**:
  - slippage fijo en %;
  - órdenes completas;
  - sin libro de órdenes ni latencia.
- **Salidas protectoras en tiempo real**:
  - se evalúan al cierre de cada vela y se ejecutan a mercado; no hay órdenes stop en el exchange, así que
    el precio puede pasar el stop entre cierres;
  - el backtest, en cambio, ejecuta en el nivel del stop o en la apertura si hubo gap, y por eso es algo
    más optimista.
- **Spot y solo largo.** Varios pares solo con `jev trend`, cada uno con su parte del capital: BTC y ETH se
  mueven juntos, así que no son una gran diversificación.
- `trend`, `paper`, `decide` y `download` leen datos públicos del exchange real. `live` usa el mismo exchange
  (testnet o mainnet) para datos y órdenes: en testnet, sus stops se disparan con precios que no existieron.
- El presupuesto diario de IA se lleva en memoria y se reinicia al reiniciar el proceso.
- Jev está en acceso anticipado: su precio, su latencia y sus respuestas pueden cambiar.
- Los tests no ejercitan las APIs reales de TypeSafe, Anthropic ni los exchanges (todo es offline, con el
  SDK real de Jev contra un transporte simulado). Probá en testnet antes de cualquier otra cosa.

## Roadmap

- Órdenes stop/OCO en el exchange para el modo live, para que la protección no dependa del cierre de vela.
- Decidir en 2027 si `jev trend` se confirma o se descarta, con al menos un año de paper.
- Repetir `jev skill` con velas diarias cuando haya 30 ventanas independientes (alrededor de un año).
- Un límite de riesgo a nivel cartera.
- Alertas fuera de la computadora (email o Telegram): `jev health --notify` solo avisa en la Mac.
- Panel web de solo lectura sobre el journal.
- Modelo de slippage basado en la profundidad del libro.

## Licencia y aviso legal

MIT. Este software se entrega "tal cual", sin garantías. Nada de lo que hay en este repositorio es
asesoramiento financiero, y los resultados pasados o simulados no garantizan resultados futuros.
