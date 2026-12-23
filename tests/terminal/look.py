"""What a real MetaTrader 5 does: without an account, and with a demo account when the repository has one.

Without an account it only looks. With one it starts the terminal as the owner of the desk would, sends the
one small order of `desk try-order` and lets the whole desk work for a while in its simulation.
"""

import ctypes
import os
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

import MetaTrader5 as mt5
import numpy as np
import psutil

from desk import supervisor
from desk.clock import SystemClock

HERE = Path(__file__).parent
ROOT = HERE.parent.parent
TERMINAL = Path(r"C:\Program Files\MetaTrader 5\terminal64.exe")
WORK = Path(os.environ["RUNNER_TEMP"])
WM_CLOSE = 0x0010
DESK = [sys.executable, "-m", "desk"]
SETTINGS = (ROOT / "config/desk.toml").read_text(encoding="utf-8")
user32 = ctypes.WinDLL("user32", use_last_error=True)


def say(*words):
    print(time.strftime("%H:%M:%S"), *words, flush=True)


def picture(name):
    """The desktop. Not once an account is logged in: its number and its owner's name may stand there."""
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


def close(window):
    user32.PostMessageW(wintypes.HWND(window), WM_CLOSE, 0, 0)
    time.sleep(4)


def timed(what, call, limit=30, show=lambda answer: answer):
    """The answer of a call that may never come back."""
    box = []
    begun = time.monotonic()
    thread = threading.Thread(target=lambda: box.append((call(), mt5.last_error())), daemon=True)
    thread.start()
    thread.join(limit)
    said = (show(box[0][0]), box[0][1]) if box else "NO ANSWER"
    say(what, "->", said, f"after {time.monotonic() - begun:.2f} s")
    return box[0][0] if box else None


def attempt(name, seconds=25):
    say(f"--- {name}: windows", [w[1:] for w in windows()])
    begun = time.monotonic()
    done = mt5.initialize(str(TERMINAL), timeout=seconds * 1000)
    say(f"--- {name}: initialize {done} after {time.monotonic() - begun:.1f} s", mt5.last_error())
    return done


def settings():
    """The terminal's own settings about programs, to know how each switch is called there."""
    for file in sorted((Path.home() / "AppData/Roaming/MetaQuotes/Terminal").glob("*/config/common.ini")):
        text = file.read_bytes()
        words = text.decode("utf-16" if text[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8", "replace")
        for part in ("[Charts]", "[Experts]"):
            if part in words:
                say(file.parent.parent.name[:6], part, words.split(part)[1].split("[")[0].split())


def leave():
    """End the terminal as the supervisor does when it does not let the desk in."""
    say("--- closing, windows", [w[1:] for w in windows()])
    begun = time.monotonic()
    said = supervisor.close_terminal(TERMINAL, SystemClock())
    say(f"--- closed: {said} after {time.monotonic() - begun:.1f} s, processes {pids()}")


def desk(*words, limit=600):
    """What the program says, which then stands in the log too, and its exit code."""
    say("--- desk", *words)
    ended = subprocess.run(
        [*DESK, *words], cwd=ROOT, check=False, timeout=limit, encoding="utf-8", errors="replace",
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        env=os.environ | {"PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"},  # the last line stays last
    )  # fmt: skip
    print(ended.stdout, end="", flush=True)
    say("--- exit code", ended.returncode)
    return ended.stdout, ended.returncode


def tell(verdict, answer=""):
    """For the owner, on the page of the run. GitHub hides the secrets there as it does in the log."""
    say(verdict)
    page = Path(os.environ.get("GITHUB_STEP_SUMMARY") or WORK / "summary.md")
    with page.open("a", encoding="utf-8") as summary:
        summary.write(f"## {verdict}\n\n" + (f"```\n{answer.strip()}\n```\n\n" if answer else ""))


def configure(login=0, server=""):
    """What the owner changes in the settings. Only a runner that is thrown away has its settings changed."""
    text = SETTINGS
    for old, new in (
        ('"C:/MT5/terminal64.exe"', f'"{TERMINAL.as_posix()}"'),
        ("login = 0 ", f"login = {int(login)} "),
        ('server = "" ', f'server = "{server}" '),
        ("enabled = true", "enabled = false"),
    ):
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    (ROOT / "config/desk.toml").write_text(text, encoding="utf-8")


def package():
    """What the package itself takes and gives. It reads an order before it looks for a terminal."""
    say("offered:", *(n for n in dir(mt5) if not n.isupper()))
    for kind in tuple.__subclasses__():
        if hasattr(kind, "n_fields") and kind.__module__ not in ("sys", "time", "os", "posix", "nt"):
            fields = [k for k, v in vars(kind).items() if type(v).__name__ == "member_descriptor"]
            say(f"{kind.__module__}.{kind.__qualname__}", kind.n_fields, *fields)
    order = {
        "action": 1, "symbol": "XAUUSD", "type": 0, "volume": 0.02, "price": 3600.18, "deviation": 30,
        "magic": 26122200, "comment": "t000123", "type_time": 0, "type_filling": 0,
        "sl": 3590.0, "tp": 3620.0,
    }  # fmt: skip
    changes = (
        {}, {"position": 5}, {"position": np.int64(5)}, {"type": np.int64(0)}, {"volume": 1}, {"price": 3600},
        {"sl": 0}, {"magic": 1.0}, {"comment": "x" * 29}, {"comment": "x" * 30}, {"symbol": "x" * 29},
        {"symbol": "x" * 30}, {"comment": None}, {"stop_loss": 3590.0}, {"price": np.float64(3600.5)},
        {"volume": np.float32(0.5)}, {"deviation": -5}, {"magic": -1}, {"position": -1},
    )  # fmt: skip
    for change in changes:
        timed(f"send {change}", lambda change=change: mt5.order_send(order | change))
        timed(f"check {change}", lambda change=change: mt5.order_check(order | change))
    now = int(time.time())
    for name, *arguments in (
        ("terminal_info",), ("account_info",), ("symbols_get",), ("positions_get",),
        ("symbol_info", "XAUUSD"), ("symbol_info", 5), ("symbol_info", "x" * 30),
        ("symbol_select", "XAUUSD", True),
        ("symbol_info_tick", "XAUUSD"), ("symbol_info_tick", 5), ("history_deals_get", now - 9, now),
        ("history_deals_get", "a", "b"), ("copy_rates_range", "XAUUSD", 1, now - 9, now),
        ("copy_rates_range", "XAUUSD", 1), ("copy_rates_range", "XAUUSD", "1", now - 9, now),
        ("order_calc_profit", 0, "XAUUSD", 0.02, 3600.0, 3590.0), ("order_calc_profit", 0, "XAUUSD"),
        ("order_calc_margin", 0, "XAUUSD", 0.02, 3600.0), ("order_calc_margin", 0, 5, 0.02, 3600.0),
    ):  # fmt: skip
        timed(f"{name} {arguments}", lambda name=name, arguments=arguments: getattr(mt5, name)(*arguments))
    nowhere = str(WORK / "nowhere" / "terminal64.exe")
    timed("a path to nothing", lambda: mt5.initialize(path=nowhere, timeout=60000), limit=120)
    timed("a timeout in words", lambda: mt5.initialize(path=nowhere, timeout="60000"), limit=120)
    mt5.shutdown()


def without_account():
    package()
    timed("commands of all processes", lambda: supervisor.left_behind([sys.executable, "nobody runs this"]))
    connected = attempt("as it starts")
    picture("start")
    for _ in range(24):  # the update is offered a minute or two after the start
        if connected or any("LiveUpdate" in w[2] for w in dialogs()):
            break
        time.sleep(5)
    if not connected:
        connected = attempt("with everything open")
    mt5.shutdown()
    settings()
    leave()  # with everything open: this is how the supervisor would find it
    attempt("started again by the package")
    while dialogs():
        window, _, title, _ = dialogs()[0]
        close(window)
        attempt(f"after closing {title!r}")
    mt5.shutdown()
    configure()
    desk("doctor")
    desk("try-order")
    leave()


def private(row):
    """An answer about the account without the name of its owner."""
    return {k: v for k, v in row._asdict().items() if k not in ("name", "login")} if row else row


def questions():
    for name in ("version", "terminal_info", "symbols_total", "positions_total"):
        timed(name, getattr(mt5, name))
    timed("account_info", mt5.account_info, show=private)
    symbols = timed("symbols_get", lambda: [s.name for s in mt5.symbols_get() or ()], show=len) or []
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


def log_in(login, password, server):
    """Start the terminal with the account, as the owner does once by hand. The password does not stay."""
    file = WORK / "login.ini"
    file.write_text(
        f"[Common]\nLogin={login}\nPassword={password}\nServer={server}\nKeepPrivate=1\n"
        "[Experts]\nEnabled=1\nAllowLiveTrading=1\nAllowDllImport=0\nAccount=0\nProfile=0\nApi=0\n",
        encoding="utf-8",
    )
    try:
        for _ in range(2):  # a terminal that has just updated itself starts anew without the file
            subprocess.Popen([str(TERMINAL), f"/config:{file}"])
            for _ in range(4):
                found = mt5.account_info() if attempt("with the account") else None
                if found and found.login == int(login):
                    return True
                time.sleep(10)
            mt5.shutdown()
            leave()
    finally:
        file.unlink()
    return False


def with_account(login, password, server):
    if not log_in(login, password, server):
        tell("Terminal nie zalogował się na rachunek, sprawdź trzy sekrety: numer, hasło i nazwę serwera")
        return 1
    questions()
    # an ordinary window of the terminal that waits for a person: Tools, Options
    main_window = next((w[0] for w in windows() if "MetaTrader" in w[1]), 0)
    user32.SetForegroundWindow(wintypes.HWND(main_window))
    for key, up in ((0x11, 0), (0x4F, 0), (0x4F, 2), (0x11, 2)):  # Ctrl+O
        user32.keybd_event(key, 0, up, 0)
        time.sleep(0.1)
    time.sleep(3)
    say("windows", [w[1:] for w in windows()])
    timed("terminal_info with a window open", mt5.terminal_info)
    mt5.shutdown()
    attempt("anew with a window open")
    for window, *_ in dialogs():
        close(window)
    mt5.shutdown()
    settings()

    configure(login, server)
    desk("doctor")
    answer, failed = desk("try-order")
    tell("Zlecenie NIE przeszło całej drogi" if failed else "Zlecenie przeszło całą drogę", answer)

    leave()  # the desk has to find its way back by itself: the terminal remembers the account
    log = WORK / "up.log"
    working = supervisor.spawn([*DESK, "up"], log, ROOT)
    for _ in range(3):
        time.sleep(150)
        answer, _ = desk("status")
    tell("Cały system po kilku minutach symulacji", answer)
    say("the desk ends:", supervisor.end([working], SystemClock()) == [])
    desk("report")
    desk("verify")
    for file in [log, *sorted((ROOT / "var/logs").glob("*.log"))]:
        lines = file.read_text(encoding="utf-8", errors="replace").splitlines()
        say("\n    ".join([file.name, *lines[-40:]]))
    leave()
    return failed


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    secrets = {name: os.environ.get(name, "").strip() for name in ("MT5_LOGIN", "MT5_PASSWORD", "MT5_SERVER")}
    missing = [name for name, value in secrets.items() if not value]
    by_hand = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    if missing and (by_hand or len(missing) < len(secrets)):  # a green run without an order would deceive
        tell(f"Zlecenia nie wysłano, brakuje sekretów: {', '.join(missing)}")
        return 1
    if not missing and not secrets["MT5_LOGIN"].isdecimal():
        tell("Zlecenia nie wysłano, sekret MT5_LOGIN to sam numer rachunku, bez liter i spacji")
        return 1
    without_account()
    if missing:
        say("no account in the secrets of the repository, so this is all")
        return 0
    return with_account(*secrets.values())


if __name__ == "__main__":
    sys.exit(main())
