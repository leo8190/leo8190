# Jev Trader · Estado

## Examen con datos nuevos — 25/12/2026

- **`jev trend` no le gana a comprar y mantener.** Ganó 1 de 3 períodos no usados para ajustar (meta: 3 de 3). El examen
  principal (20 monedas, 01/04/2025 → 23/12/2026) da +0,8 % contra −52,8 %, pero con 7,6 % invertido y −0,5 % con costos
  dobles: **no demostrado**.
- Protocolo escrito y commiteado antes de los resultados. Detalle y cómo repetirlo: `examen/RESULTADOS.md`.
- Los datos hasta el 23/12/2026 quedan usados: no sirven para elegir ni reajustar otra estrategia.
- No cambió el bot. `jev/evaluate.py` sólo suma un campo interno que lee el examen.
- El historial de Binance se puede leer desde la nube: `examen/descargar.py`.

## Ahora — 22/12/2026, 17:55 ART

- **Corre solo** con launchd, en simulación: `com.leonardo.jevtrader.trend` (paper, 1.000 USDT simulados), `.trend-testnet` (1.000 USDT de prueba) y `.health` (control diario a las 10:00 y al iniciar sesión, avisa si algo se paró). Decide una vez por día, al cierre de las 21:00 ART.
- Revisar: `.venv/bin/jev health`. Logs: `logs/trend.log`, `logs/trend_testnet.log`, `logs/health.log`.
- Detener: `launchctl bootout gui/$(id -u)/com.leonardo.jevtrader.trend` (y `.trend-testnet`, `.health`). Activar: `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.leonardo.jevtrader.trend.plist`.
- **Dinero real: no.** `jev trend` no tiene ese modo, y la estrategia todavía no lo justifica (abajo).

- **Primer cierre diario verificado** (22/12, 21:00 ART): BTC y ETH decidieron en paper y en testnet en menos de 25 segundos. BTC compró (paper 0,00098 a 48.106; testnet 0,00097 a 39.732, un precio ficticio) y ETH mantuvo. Un error de red de Binance se reintentó solo.

### Laboratorio — 25/12/2026

- `python -m jev.audit`: juzga cualquier estrategia a partir de sus pesos diarios, sin conocerla. `python -m jev.classics`: 10 estrategias de manual con el mismo examen.
- Un test impide commitear rutas personales o claves, y GitHub corre la suite en cada cambio.

### Por qué se cambió la estrategia

| Qué se midió | Resultado |
|---|---|
| Paper 1h (reglas + Jev), 01/10 al 22/12 | 22 operaciones, 4 ganadoras, **−23,26 USDT** sobre 1.000. Se perdió el 17 % de las velas (Mac apagada o error de red) |
| Testnet 1h, 09/10 al 22/12 | 19 operaciones, 4 ganadoras, −3,08 USDT sobre 100. 10 de sus 11 stops fueron falsos: la testnet tiene precios que no existieron |
| Reglas 1h, historia real 2020-2026 (`jev evaluate`) | BTC −0,24 % y ETH −0,22 % por operación después de costos: **pierden** |
| 1.441 pronósticos de Jev en vivo (`jev skill`) | AUC 0,48 (0,40 a 0,55): **no acierta** |

Se escribió el protocolo antes de mirar resultados (diseño hasta 2022, validación 2023-2024, examen 2025-2026 una sola vez) y se compararon 15 variantes publicadas de tendencia. Quedó un ensamble de rupturas diarias en BTC y ETH con tamaño por volatilidad.

| Período | Estrategia nueva | Comprar y mantener |
|---|---:|---:|
| 2018-2026 | +191,6 % (13,7 % anual), caída máx. 15,2 % | +491,0 %, caída máx. 76,8 % |
| **Examen: 2025-2026** | **−4,6 %**, caída máx. 15,1 % | −54,1 %, caída máx. 68,7 % |

- **No pasó el criterio fijado de antemano** (no perder en 2025-2026 con costos dobles): perdió 6,4 %. Entra como candidata en simulación, no como estrategia aprobada. No hay que elegir otra mirando 2025-2026: ese examen ya se usó.
- Desde el 01/10/2026 habría perdido 4,9 %, más que el bot anterior (2,3 %).
- Jev pasó de confirmar compras a **observador**: su pronóstico diario se guarda, sin voto.
- Un año de paper no alcanza para confirmarla: con una ventaja buena (ratio de información 1) harían falta unos 8 años. El paper controla que el bot funcione; la ventaja se mide con más monedas y más historia.

### Cambios de esta versión

- `jev trend`, `jev health`, `jev skill`, `jev evaluate --engine trend` y los modos `trend` y `trend-testnet` de `jev.secure`.
- Un error de red ya no pierde la vela: se reintenta hasta que vuelve (en paper 1h habían sido 30 velas).
- **Defecto corregido:** dos señales de parada seguidas trababan el bot para siempre, y al reiniciar quedaba vivo junto al nuevo. Ahora la parada es segura, el lanzador espera al bot y un journal admite un solo proceso.
- Las sesiones viejas de 1h quedaron detenidas y sin posición. Journals intactos; sus LaunchAgents están como `*.plist.disabled`.
- Reiniciado el 22/12 en paper y testnet: retoma el estado, sin órdenes duplicadas. Primera compra: ETH, 4,6 % del capital de su par (paper a 1.519,25; testnet a 1.478,01).

### Simulación en la nube — 25/12/2026

- `python -m jev.cloud --state DIR`: la tendencia diaria en paper, sin Mac ni claves, con las velas del archivo oficial de Binance. El estado queda en los archivos del proyecto de Claude (`jev-cloud/`), donde también está `correr.sh`.
- Verificado con datos reales: velas del 21 al 24/12, total simulado 1.002,19 USDT (+0,22 %; comprar y mantener +7,09 %). Repite la primera compra de BTC de la Mac (0,00098 el 22/12, a 48.058 contra 48.106). Cuatro días no dicen nada sobre la estrategia.
- La Mac sigue corriendo igual. Su registro y el de la nube son independientes.
- Revisado por otro hilo, que intentó romperlo con datos raros, huecos, archivos dañados y corridas repetidas o a la vez. Se corrigieron 8 fallas, cada una con su prueba; la más importante: si una corrida fallaba, `estado.txt` seguía diciendo «Todo en orden». Límite conocido: un precio equivocado pero creíble dentro de la copia local de velas no se detecta.

---

## Historial

Verificado: 2026-10-05T19:01:54.231027-03:00 (Argentina). Rama: `claude/jeb-crypto-trading-app-vp8iqt`.

## Confirmado

- Las dos simulaciones estaban detenidas; se reanudaron el 04/10/2026 conservando el estado y los journals. Procesos independientes con salida inmediata al log.
- Datos públicos de Binance y Jev real: respuesta HTTP 200 y nueva decisión HOLD en ambas sesiones.
- Rama actualizada con el nuevo `jev doctor` de solo lectura. Su prueba de CLI quedó aislada de la `.env` real; suite completa verificada: **666 tests pasan**.
- Los archivos temporales SQLite `-wal` y `-shm` también quedan ignorados por Git.
- Solo dinero simulado. `JEV_MODE=paper` y `JEV_USE_TESTNET=true` forzados al iniciar. Sin posiciones abiertas ni kill switch.

| Sesión | Saldo simulado USDT | Operaciones cerradas | PnL realizado USDT | Decisiones | Costo IA del journal USD |
|---|---:|---:|---:|---:|---:|
| 5m | 1000.00 | 0 | 0.00 | 782 | 0.04095748 |
| 1h | 997.81 | 1 | -2.19 | 63 | 0.00317171 |

Los costos son los registrados por el bot con su tarifa configurada; no una conciliación de la facturación del proveedor. Las cifras de rendimiento cubren las decisiones procesadas, con una pausa entre el 03/10 y la reanudación del 04/10. No constituyen una medición continua.

## Revisar y detener

Desde `jev-trader/`:

```bash
.venv/bin/jev status
.venv/bin/jev status --journal jev_paper_1h.sqlite3
```

Logs y PIDs: `logs/paper_5m.log`, `logs/paper_1h.log`, `logs/paper_5m.pid`, `logs/paper_1h.pid` (ignorados por Git). No hay un servicio de reinicio automático instalado.

## Próximo paso

- API key y secret de Binance Spot Testnet creados el 04/10/2026. Con la regla nueva del 05/10/2026, Leonardo debe guardarlos en 1Password; `.env` sólo tendrá referencias `op://` verificadas para `JEV_API_KEY` y `JEV_API_SECRET`. No se ejecutó `jev live`. No copiar valores secretos al archivo, al chat ni a Git.
- Una vez disponibles, prueba corta con journal separado y capital acotado de prueba:

```bash
.venv/bin/python -m jev.secure live
```

Comando de la prueba futura: no fue ejecutado. Requiere primero referencias verificadas en `.env` y el bootstrap de la cuenta de servicio desde el Llavero, según la guía canónica de credenciales. Una decisión HOLD puede comprobar conectividad sin enviar órdenes.

- Dinero real: pendiente de confirmación explícita de Leonardo; monto chico, capital máximo, key sin retiros y whitelist de IP.

## Alta de credenciales — del 04 al 08/10/2026

- Claves de Binance Spot Testnet creadas (sólo TRADE y USER_DATA) y guardadas en 1Password junto con la de TypeSafe. El bot las recibe con `op run`, a través de una cuenta de servicio de sólo lectura limitada a una bóveda. Ninguna clave quedó en archivos, logs ni Git.
- `python -m jev.secure doctor` verificado el 08/10/2026. En esos días no hubo órdenes ni dinero real.
- Revisión del paper del 05/10: 297 decisiones nuevas, ninguna operación ni posición abierta. Saldos simulados 1.000,00 (5m) y 997,81 USDT (1h).
- El detalle operativo se sacó de este archivo el 25/12/2026 porque el repo es público: no hace falta para usar el bot.

## Credenciales resueltas y sesiones activas — 08/10/2026, 22:20 ART

- Ítem `Jev Trader` creado en la bóveda Codex por otro chat a pedido de Leonardo. `python -m jev.secure doctor`: ✓ clave TypeSafe, API de Jev 421 ms, datos de Binance. Ninguna clave se mostró ni se escribió en archivos.
- `.env`: se vació `TYPESAFE_API_KEY`. Las claves sólo quedan en 1Password.
- Paper 1h reanudado con `python -m jev.secure paper` (journal `jev_paper_1h.sqlite3`, log `logs/paper_1h.log`, PID en `logs/paper_1h.pid`). La sesión 5m no se reanuda: con 0,3 % de costo, Jev nunca compra en 5m.
- Testnet verificada con `python -m jev.secure live --max-iterations 1`: autenticación OK, saldo de prueba 10.000 USDT + 1 BTC no gestionado, decisión HOLD, sin órdenes. Queda corriendo en 1h (journal `jev_testnet.sqlite3`, log `logs/testnet_1h.log`, PID en `logs/testnet_1h.pid`, capital máximo 100 USDT de prueba). El envío de órdenes todavía no se ejercitó: ocurrirá con la primera entrada aprobada.
- Dinero real: no usado. Requiere confirmación explícita de Leonardo y que él mismo lo lance.

## Arranque automático — 12/10/2026

- Las sesiones se habían detenido el 10/10 (~01:00 ART, antes de reinicios de la Mac). Resultado acumulado paper 1h: 2 operaciones, ambas perdedoras, PnL realizado −4,44 USDT simulados. Testnet: 0 operaciones.
- Ahora corren como LaunchAgents de launchd (arrancan al iniciar sesión y se reinician si fallan, con 5 min de espera): `~/Library/LaunchAgents/com.leonardo.jevtrader.paper.plist` y `com.leonardo.jevtrader.testnet.plist`. Ambos usan `python -m jev.secure` (claves desde 1Password) y escriben en `logs/paper_1h.log` y `logs/testnet_1h.log`.
- Detener: `launchctl bootout gui/$(id -u)/com.leonardo.jevtrader.paper` (y `.testnet`). Volver a activar: `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.leonardo.jevtrader.paper.plist`.
- Ya no usar `nohup` ni los PID de `logs/*.pid`: dos procesos sobre el mismo journal se pisarían.

## Primera operación en testnet — VERIFICADO 16/10/2026

- Testnet ejecutó su primera operación con órdenes reales de prueba (order id 3271287 y 3418435): compra de 0,00018 BTC (~15 USDT) a 82.348,01 y venta por señal de las reglas a 82.015,31. PnL −0,06 USDT (−0,40 %). La testnet informó comisión 0; en mainnet serían ~0,1 % por lado.
- El arranque automático funcionó: las sesiones se reanudaron solas después de los reinicios del 13/10 y del 15/10.
- Paper 1h sin operaciones nuevas: 2 cerradas, PnL −4,44 USDT simulados. Jev sigue vetando entradas porque el valor esperado después de costos es negativo.

## Evaluación con historia real — pendiente de correr — 12/11/2026

- Motivo: hasta el último registro (16/10) hubo 3 operaciones en unas dos semanas de paper y testnet. A ese ritmo, juntar las 30 que piden los informes lleva unos cinco meses.
- Nuevo comando `jev evaluate` (sesión en la nube, **714 tests pasan**): walk-forward del motor `rules` sobre velas históricas, con veredicto `pierde`, `no concluyente` o `ventaja`. Probado sólo con datos sintéticos: desde la nube la red bloquea a Binance.
- Próximo paso, en la Mac (sólo datos públicos, sin claves ni órdenes):

```bash
.venv/bin/jev download --symbol BTC/USDT --timeframe 1h --since 2025-11-01 --out data/btc_1h.csv
.venv/bin/jev download --symbol ETH/USDT --timeframe 1h --since 2025-11-01 --out data/eth_1h.csv
.venv/bin/jev evaluate --timeframe 1h --csv BTC/USDT=data/btc_1h.csv --csv ETH/USDT=data/eth_1h.csv --json reports/evaluate_1h.json
```

- Si el veredicto es `pierde` o `no concluyente`, la estrategia de reglas no justifica dinero real: hay que cambiarla antes de seguir juntando operaciones.
