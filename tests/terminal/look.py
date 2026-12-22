"""What a real MetaTrader 5 answers while a window waits for a person, and what it answers without an account.

It only looks: it opens no account and sends no order.
"""

import ctypes
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

import MetaTrader5 as mt5
import psutil

HERE = Path(__file__).parent
TERMINAL = Path(r"C:\Program Files\MetaTrader 5\terminal64.exe")
WM_CLOSE, WM_COMMAND = 0x0010, 0x0111
user32 = ctypes.WinDLL("user32", use_last_error=True)


def say(*words):
    print(time.strftime("%H:%M:%S"), *words, flush=True)


def picture(name):
    script = [
        "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-File", str(HERE / "picture.ps1"), "-Name", name,
    ]  # fmt: skip
    subprocess.run(script, check=False, timeout=60)


def pids():
    return {p.pid for p in psutil.process_iter(["name"]) if p.info["name"] == "terminal64.exe"}


def windows():
    """Visible windows of the terminal from front to back: handle, class, title, whether it takes input."""
    found, own = [], pids()

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(window, _):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(wintypes.HWND(window), ctypes.byref(pid))
        if pid.value in own and user32.IsWindowVisible(wintypes.HWND(window)):
            kind, title = ctypes.create_unicode_buffer(64), ctypes.create_unicode_buffer(200)
            user32.GetClassNameW(wintypes.HWND(window), kind, 64)
            user32.GetWindowTextW(wintypes.HWND(window), title, 200)
            free = bool(user32.IsWindowEnabled(wintypes.HWND(window)))
            found.append((window, kind.value, title.value, free))
        return True

    user32.EnumWindows(each, 0)
    return found


def dialogs():
    return [w for w in windows() if w[1] == "#32770"]


def timed(what, call, limit=30):
    """The answer of a call that may never come back."""
    box = []
    begun = time.monotonic()
    thread = threading.Thread(target=lambda: box.append((call(), mt5.last_error())), daemon=True)
    thread.start()
    thread.join(limit)
    say(what, "->", box[0] if box else "NO ANSWER", f"after {time.monotonic() - begun:.2f} s")
    return box[0][0] if box else None


def attempt(name, seconds=25):
    say(f"--- {name}: windows", [w[1:] for w in windows()])
    begun = time.monotonic()
    done = mt5.initialize(str(TERMINAL), timeout=seconds * 1000)
    say(f"--- {name}: initialize {done} after {time.monotonic() - begun:.1f} s", mt5.last_error())
    return done


def everything():
    for name in ("version", "terminal_info", "account_info", "symbols_total", "positions_total"):
        timed(name, getattr(mt5, name))
    symbols = timed("symbols_get", lambda: [s.name for s in mt5.symbols_get() or ()]) or []
    for name in [s for s in ("EURUSD", "XAUUSD") if s in symbols]:
        timed(f"select {name}", lambda name=name: mt5.symbol_select(name, True))
        info = timed(f"info {name}", lambda name=name: mt5.symbol_info(name))
        timed(f"tick {name}", lambda name=name: mt5.symbol_info_tick(name))
        timed(f"bars {name}", lambda name=name: mt5.copy_rates_from_pos(name, mt5.TIMEFRAME_H1, 0, 3))
        if info:
            order = {
                "action": mt5.TRADE_ACTION_DEAL, "symbol": name, "volume": info.volume_min,
                "type": mt5.ORDER_TYPE_BUY, "price": info.ask, "sl": info.ask * 0.99,
                "deviation": 10, "magic": 1, "comment": "only a question",
            }  # fmt: skip
            timed(f"check {name}", lambda order=order: mt5.order_check(order))


def main():
    connected = attempt("as it starts")
    picture("start")
    for _ in range(24):  # the update is offered a minute or two after the start
        if connected or any("LiveUpdate" in w[2] for w in dialogs()):
            break
        time.sleep(5)
    if not connected:
        connected = attempt("with everything open")
    while not connected and dialogs():
        window, _, title, _ = dialogs()[0]
        user32.PostMessageW(wintypes.HWND(window), WM_CLOSE, 0, 0)
        time.sleep(4)
        connected = attempt(f"after closing {title!r}")
    picture("closed")
    if connected:
        everything()
        # an ordinary window of the terminal that waits for a person: Tools, Options
        main_window = next((w[0] for w in windows() if "MetaTrader" in w[1]), 0)
        user32.SetForegroundWindow(wintypes.HWND(main_window))
        for key, up in ((0x11, 0), (0x4F, 0), (0x4F, 2), (0x11, 2)):  # Ctrl+O
            user32.keybd_event(key, 0, up, 0)
            time.sleep(0.1)
        time.sleep(3)
        say("windows", [w[1:] for w in windows()])
        picture("options")
        timed("terminal_info with a window open", mt5.terminal_info)
        timed("symbols_total with a window open", mt5.symbols_total)
        mt5.shutdown()
        attempt("anew with a window open")
        for window, *_ in dialogs():
            user32.PostMessageW(wintypes.HWND(window), WM_CLOSE, 0, 0)
        time.sleep(2)
        mt5.shutdown()
    say("logs of the terminal")
    for log in sorted((Path.home() / "AppData/Roaming/MetaQuotes/Terminal").glob("*/logs/*.log")):
        for line in log.read_text(encoding="utf-16", errors="replace").splitlines()[-60:]:
            print("   ", line[:200], flush=True)
    return 0 if connected else 1


if __name__ == "__main__":
    sys.exit(main())
