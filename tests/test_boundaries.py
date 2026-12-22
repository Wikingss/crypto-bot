"""Borders inside the program. A later change could cross one of them while every other test still passes."""

import ast
from collections.abc import Iterator
from pathlib import Path

import pytest

SRC = Path(__file__).parents[1] / "src" / "desk"
#: Everything that opens, sizes, allows or forbids trades.
TRADING = {
    "desk.audit",
    "desk.broker",
    "desk.cli",
    "desk.execution",
    "desk.gate",
    "desk.registry",
    "desk.riskbook",
    "desk.supervisor",
    "desk.trader",
    "desk.tryout",
}


def module_name(path: Path) -> str:
    parts = ("desk", *path.relative_to(SRC).with_suffix("").parts)
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


TREES = {module_name(p): ast.parse(p.read_text(encoding="utf-8")) for p in SRC.rglob("*.py")}


def references(tree: ast.AST, *names: str) -> set[str]:
    """Every mention `something.name`, also one that is not called on the spot, as written in the code."""
    return {ast.unparse(n) for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr in names}


def imported(tree: ast.AST) -> Iterator[str]:
    """Names of modules, wherever in the file the import stands, with the packages around them."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            found = [f"{node.module}.{a.name}" for a in node.names]
        else:
            continue
        for name in found:
            parts = name.split(".")
            yield from (".".join(parts[:n]) for n in range(1, len(parts) + 1))


def within_reach(start: str) -> set[str]:
    """The modules of the desk that a process gets hold of, directly or through others."""
    seen: set[str] = set()
    ahead = [start]
    while ahead:
        name = ahead.pop()
        if name in TREES and name not in seen:
            seen.add(name)
            ahead += imported(TREES[name])
    return seen


def where(*names: str) -> dict[str, set[str]]:
    return {module: found for module, tree in TREES.items() if (found := references(tree, *names))}


def test_orders_leave_through_one_module_only():
    assert where("send", "order_send") == {
        "desk.execution": {"self._broker.send", "broker.send"},
        "desk.broker.mt5": {"self._api.order_send"},
        "desk.doctor": {"line.send"},  # a question to a time server
    }


def test_only_the_adapter_knows_the_library_of_the_broker():
    assert [module for module, tree in TREES.items() if "MetaTrader5" in imported(tree)] == [
        "desk.broker.mt5"
    ]


@pytest.mark.parametrize("process", ["desk.ai.runner", "desk.api.app"])
def test_language_models_and_the_panel_have_no_hold_on_trading(process):
    assert within_reach(process) & TRADING == set()


def test_the_collector_only_reads_from_the_broker():
    assert within_reach("desk.collector") & TRADING == {"desk.broker"}


def test_language_models_cannot_touch_a_switch():
    ai = {m: t for m, t in TREES.items() if m.startswith("desk.ai")}
    used = {ast.unparse(n) for t in ai.values() for n in ast.walk(t) if isinstance(n, ast.Attribute)}
    assert {text for text in used if text.startswith("switches.")} == {"switches.mode"}
    assert not {text for text in used if text.endswith(".set_control")}


def test_modules_are_loaded_by_name_only_where_the_processes_start():
    ways = {"importlib.import_module", "runpy"}
    assert [m for m, t in TREES.items() if ways & set(imported(t))] == ["desk.cli"]


def test_the_time_comes_from_the_clock_of_the_desk():
    real = {
        "datetime.now",
        "datetime.today",
        "datetime.utcnow",
        "date.today",
        "time.time",
        "_time.sleep",
        "time.sleep",
    }
    found = where("now", "today", "utcnow", "time", "sleep")
    assert {module for module, texts in found.items() if texts & real} == {"desk.clock", "desk.broker.replay"}


@pytest.mark.parametrize(
    ("code", "found"),
    [
        ("def f(b):\n    return b.market.send(1)", {"b.market.send"}),
        ("call = self._broker.send\ncall(order)", {"self._broker.send"}),
        ("def f(b):\n    return b.sender(1)", set()),
    ],
)
def test_a_mention_is_found_however_it_is_written(code, found):
    assert references(ast.parse(code), "send") == found


@pytest.mark.parametrize(
    "code",
    [
        "from desk.broker.mt5 import Mt5Broker",
        "from desk.broker import mt5",
        "import desk.broker.mt5 as harmless",
        "def f():\n    from desk import broker",
    ],
)
def test_an_import_is_found_wherever_it_stands(code):
    assert "desk.broker" in set(imported(ast.parse(code)))
