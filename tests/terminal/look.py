"""What a freshly installed MetaTrader 5 answers to its own Python package. It only looks."""

import sys
import time
from pathlib import Path

import MetaTrader5 as mt5

TERMINAL = Path(r"C:\Program Files\MetaTrader 5\terminal64.exe")


def show(name: str, answer: object) -> None:
    fields = answer._asdict() if hasattr(answer, "_asdict") else answer
    if isinstance(fields, dict):
        fields = {k: "***" if k in ("login", "name", "community_account") else v for k, v in fields.items()}
    print(f"{name}: {fields!r}; {mt5.last_error()}", flush=True)


for _attempt in range(6):
    begun = time.monotonic()
    done = mt5.initialize(str(TERMINAL), timeout=60_000)
    print(f"initialize: {done} after {time.monotonic() - begun:.1f} s; {mt5.last_error()}", flush=True)
    if done:
        break
    time.sleep(10)
else:
    sys.exit("no connection")
show("version", mt5.version())
show("terminal", mt5.terminal_info())
show("account", mt5.account_info())
show("symbols", mt5.symbols_total())
names = [s.name for s in mt5.symbols_get() or ()]
print(names[:60])
for name in ("XAUUSD", "EURUSD", "GOLD"):
    if name in names:
        print("select", mt5.symbol_select(name, True))
        time.sleep(3)
        show(name, mt5.symbol_info(name))
        show("tick", mt5.symbol_info_tick(name))
        rates = mt5.copy_rates_from_pos(name, mt5.TIMEFRAME_M1, 0, 1000)
        print(
            "rates",
            None if rates is None else (len(rates), rates[0], rates[-1], time.time()),
            mt5.last_error(),
        )
mt5.shutdown()
