"""Borders inside the program. A later change could cross one of them while every other test still passes.

The rules read the code instead of running it, so each has a test of its own with lines that it has to find.
"""

import ast
import re
from collections.abc import Iterator
from importlib.util import resolve_name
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
#: The tables that say what trading may do and what it has done.
KEPT = {"controls", "intents", "risk_days", "risk_state", "strategies"}
#: Ways to get hold of code that no import shows. `desk mode demo` can be started like any other program.
BY_NAME = {
    "__import__",
    "eval",
    "exec",
    "import_module",
    "importlib.import_module",
    "importlib.machinery",
    "importlib.util",
    "runpy",
    "subprocess",
}
#: The switches by which something may trade that did not before.
OPENING = {"release", "set_experiments", "set_mode"}
#: The beginning of a statement that changes a table.
CHANGE = re.compile(r"\b(?:INTO|UPDATE(?:\s+OR\s+\w+)?|DELETE\s+FROM)\s+(\w+)", re.IGNORECASE)
#: The refusal of every account that is not certainly a demo account.
REFUSAL = r"if not [\w.()]+\.is_demo:\n +raise "


def parsed(code: str, package: str = "desk") -> ast.Module:
    """The code of a module in this package, its relative imports written out."""
    tree = ast.parse(code)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level:
            node.module = resolve_name("." * node.level + (node.module or ""), package)
    return tree


def _modules() -> Iterator[tuple[str, ast.Module]]:
    for path in SRC.rglob("*.py"):
        package = ".".join(("desk", *path.relative_to(SRC).parent.parts))
        name = package if path.stem == "__init__" else f"{package}.{path.stem}"
        yield name, parsed(path.read_text(encoding="utf-8"), package)


TREES = dict(_modules())


def references(tree: ast.AST, *names: str) -> set[str]:
    """Every mention of a name as written in the code: `something.name`, also one that is not called on the
    spot, and the name as a text, because `getattr` needs no more."""
    return {
        ast.unparse(n)
        for n in ast.walk(tree)
        if (isinstance(n, ast.Attribute) and n.attr in names)
        or (isinstance(n, ast.Constant) and n.value in names)
    }


def imports(tree: ast.AST) -> Iterator[tuple[str, str]]:
    """Everything that is imported, wherever in the file, and what it is called there."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import | ast.ImportFrom):
            source = f"{node.module}." if isinstance(node, ast.ImportFrom) else ""
            yield from ((f"{source}{a.name}", a.asname or a.name) for a in node.names)


def imported(tree: ast.AST) -> Iterator[str]:
    """Names of modules, with the packages around them."""
    for name, _ in imports(tree):
        parts = name.split(".")
        yield from (".".join(parts[:n]) for n in range(1, len(parts) + 1))


def taken(tree: ast.AST, module: str) -> set[str]:
    """What the code uses of a module, whatever it calls it."""
    names = {name for full, name in imports(tree) if full == module}
    alone = {full.removeprefix(f"{module}.") for full, _ in imports(tree) if full.startswith(f"{module}.")}
    mentions = (n for n in ast.walk(tree) if isinstance(n, ast.Attribute))
    return alone | {n.attr for n in mentions if ast.unparse(n.value) in names}


def by_name(tree: ast.AST) -> set[str]:
    """Where the code gets hold of other code without an import that names it."""
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    return (names | set(imported(tree))) & BY_NAME | references(tree, *BY_NAME)


def opened(tree: ast.AST) -> set[str]:
    """The switches with which the code lets something trade. The way back to the simulation is free."""
    trading = re.search(r"\bset_mode\b(?!\([^,]*, Mode\.DRY_RUN,)", ast.unparse(tree))
    return taken(tree, "desk.switches") & (OPENING if trading else OPENING - {"set_mode"})


def settings(tree: ast.AST) -> set[str]:
    """Key and value of every entry that the code makes in the table of the switches by itself. An empty text
    stands for a mention without them."""
    return set(re.findall(r"\bset_control\b(?:\(([^,]*, [^,)]*))?", ast.unparse(tree)))


def changed(tree: ast.AST) -> set[str]:
    """The tables that the code changes, by SQL or through the helper `insert`."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.update(CHANGE.findall(node.value))
        elif isinstance(node, ast.Call) and ast.unparse(node.func).split(".")[-1] == "insert":
            given = (*node.args, *(k.value for k in node.keywords))
            found.update(a.value for a in given if isinstance(a, ast.Constant))
    return found


def unasked(tree: ast.AST) -> set[str]:
    """Functions that hand an order to the broker's library although before that nothing, in them or in what
    they call, refuses an account that is no demo account."""
    functions = [(n.name, ast.unparse(n)) for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]
    asking, asked = None, REFUSAL
    while (found := [name for name, text in functions if re.search(asked, text)]) != asking:
        asking, asked = found, "|".join([REFUSAL, *(rf"\.{name}\(" for name in found)])
    sending = [(name, text.partition("order_send")[0]) for name, text in functions if "order_send" in text]
    return {name for name, before in sending if not re.search(asked, before)}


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
        "desk.execution": {"self._broker.send"},
        "desk.broker.mt5": {"self._api.order_send"},
        "desk.doctor": {"line.send"},  # a question to a time server
    }


def test_the_adapter_asks_for_a_demo_account_before_every_order():
    assert unasked(TREES["desk.broker.mt5"]) == set()


def test_only_the_adapter_knows_the_library_of_the_broker():
    assert [module for module, tree in TREES.items() if "MetaTrader5" in imported(tree)] == [
        "desk.broker.mt5"
    ]


@pytest.mark.parametrize("process", ["desk.ai.runner", "desk.api.app"])
def test_language_models_and_the_panel_have_no_hold_on_trading(process):
    assert within_reach(process) & TRADING == set()


def test_the_collector_only_reads_from_the_broker():
    assert within_reach("desk.collector") & TRADING == {"desk.broker"}


@pytest.mark.parametrize("process", ["desk.ai.runner", "desk.api.app"])
def test_language_models_and_the_panel_change_no_table_of_trading(process):
    found = {(module, table) for module in within_reach(process) for table in changed(TREES[module]) & KEPT}
    assert found == {("desk.store.db", "controls")}  # `set_control`, of which the next tests speak


def test_only_the_command_line_opens_what_a_switch_has_closed():
    assert [module for module, tree in TREES.items() if opened(tree)] == ["desk.cli"]


def test_the_panel_moves_no_switch_but_the_one_that_stops():
    hands = within_reach("desk.api.app")
    assert {name for module in hands for name in taken(TREES[module], "desk.switches")} & OPENING == set()


@pytest.mark.parametrize(("process", "may"), [("desk.ai.runner", set()), ("desk.api.app", {"'kill', 'on'"})])
def test_past_the_switches_language_models_set_nothing_and_the_panel_only_stops(process, may):
    hands = within_reach(process) - {"desk.switches", "desk.store.db"}
    assert {text for module in hands for text in settings(TREES[module])} == may


def test_past_the_switches_nobody_moves_one_but_to_stop():
    others = [tree for module, tree in TREES.items() if module != "desk.switches"]
    found = {text for tree in others for text in settings(tree)}
    assert {text for text in found if re.search("'(mode|kill|experiments)'", text)} == {"'kill', 'on'"}


def test_language_models_cannot_touch_a_switch():
    ai = [tree for module, tree in TREES.items() if module.startswith("desk.ai")]
    assert {name for tree in ai for name in taken(tree, "desk.switches")} == {"mode"}


def test_code_is_loaded_by_name_and_programs_are_started_only_where_the_processes_start():
    assert {module for module, tree in TREES.items() if by_name(tree)} == {"desk.cli", "desk.supervisor"}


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
    assert {module for module, texts in found.items() if texts & real} == {
        "desk.clock",
        "desk.broker.replay",
        "desk.store.db",  # who holds the file is another process, and that one lives in the real time
    }


@pytest.mark.parametrize(
    ("code", "found"),
    [
        ("def f(b):\n    return b.market.send(1)", {"b.market.send"}),
        ("call = self._broker.send\ncall(order)", {"self._broker.send"}),
        ("getattr(broker, 'send')(order)", {"'send'"}),
        ("def f(b):\n    return b.sender(1)", set()),
    ],
)
def test_a_mention_is_found_however_it_is_written(code, found):
    assert references(parsed(code), "send") == found


@pytest.mark.parametrize(
    "code",
    [
        "from desk.broker.mt5 import Mt5Broker",
        "from desk.broker import mt5",
        "import desk.broker.mt5 as harmless",
        "def f():\n    from desk import broker",
        "from ..broker import mt5",
        "from .. import broker as harmless",
    ],
)
def test_an_import_is_found_wherever_it_stands(code):
    assert "desk.broker" in set(imported(parsed(code, "desk.ai")))


@pytest.mark.parametrize(
    "code",
    [
        "harmless = __import__('desk.broker.mt5', fromlist=['x'])",
        "import importlib\nimportlib.import_module('desk.broker.mt5')",
        "from importlib import import_module as harmless",
        "from importlib.util import find_spec",
        "from runpy import run_module",
        "exec('import desk.broker')",
        "import subprocess\nsubprocess.run(['desk', 'mode', 'demo'])",
    ],
)
def test_a_module_that_is_loaded_by_name_is_found(code):
    assert by_name(parsed(code))
    assert not by_name(parsed("from importlib.metadata import version"))


@pytest.mark.parametrize(
    "code",
    [
        "from desk import switches\nswitches.release(db)",
        "from desk import switches as harmless\ncall = harmless.release",
        "from desk.switches import release as harmless",
        "import desk.switches\ndesk.switches.release(db)",
        "from . import switches\nswitches.release(db)",
    ],
)
def test_a_switch_is_found_under_every_name(code):
    assert taken(parsed(code), "desk.switches") == {"release"}


SIMULATE = "switches.set_mode(db, Mode.DRY_RUN, actor='trader')"
TRADE = "switches.set_mode(db, Mode.DEMO, actor='trader')"


@pytest.mark.parametrize(
    ("code", "found"),
    [
        (SIMULATE, set()),
        (TRADE, {"set_mode"}),
        (f"{SIMULATE}\n{TRADE}", {"set_mode"}),
        ("switches.set_mode(db, Mode.DRY_RUN if careful else Mode.DEMO, actor='trader')", {"set_mode"}),
        ("call = switches.set_mode\ncall(db, Mode.DEMO)", {"set_mode"}),
        ("switches.release(db)\nswitches.set_experiments(db, True)", {"release", "set_experiments"}),
        ("switches.mode(db)\nswitches.kill(db)", set()),
    ],
)
def test_a_switch_that_lets_something_trade_is_found(code, found):
    assert opened(parsed(f"from desk import switches\n{code}")) == found


@pytest.mark.parametrize(
    ("code", "found"),
    [
        ("ctx.db.set_control('kill', 'on', actor='panel')", {"'kill', 'on'"}),
        ("db.set_control('kill', 'off')", {"'kill', 'off'"}),
        ('db.set_control(key="mode", value="DEMO", actor="ai")', {"key='mode', value='DEMO'"}),
        ("call = db.set_control\ncall('kill', 'on')", {""}),
        ("getattr(db, 'set_control')('kill', 'on')", {""}),
    ],
)
def test_a_control_that_is_set_past_the_switches_is_found(code, found):
    assert settings(parsed(code)) == found


@pytest.mark.parametrize(
    ("code", "found"),
    [
        ("con.execute(\"UPDATE controls SET value = 'DEMO' WHERE key = 'mode'\")", {"controls"}),
        ("SQL = 'insert or replace into\\n risk_state values (?)'", {"risk_state"}),
        ("con.execute(f'DELETE FROM intents WHERE id = {name}')", {"intents"}),
        ("insert(con, 'strategies', row)", {"strategies"}),
        ("ctx.db.insert('risk_days', row)", {"risk_days"}),
        ("db.insert(table='controls', row=row)", {"controls"}),
        ("db.query('SELECT value FROM controls')", set()),
    ],
)
def test_a_table_that_is_changed_is_found(code, found):
    assert changed(parsed(code)) == found


def method(name: str, *lines: str) -> str:
    return "\n    ".join([f"def {name}(self):", *lines]) + "\n"


REFUSE = "if not self.account().is_demo:\n        raise BrokerError('nie demo')"
SEND = "self._api.order_send(1)"


@pytest.mark.parametrize(
    ("code", "found"),
    [
        (method("f", REFUSE, SEND), set()),
        (method("f", "self.g()", SEND) + method("g", "self.h()") + method("h", REFUSE), set()),
        (method("f", SEND) + method("g", REFUSE), {"f"}),
        (method("f", SEND, REFUSE), {"f"}),
        (method("f", "self._ask('zlecenie', 'order_send', 1)"), {"f"}),
        (method("f", "self.g()", SEND) + method("g", "self.account().is_demo"), {"f"}),
    ],
    ids=["asked", "asked by others", "not asked", "asked too late", "called by a text", "no refusal"],
)
def test_an_order_without_the_question_for_a_demo_account_is_found(code, found):
    assert unasked(parsed(code)) == found
