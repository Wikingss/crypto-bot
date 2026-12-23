"""Every stand-in of the tests answers through the real `MetaTrader5` package. Windows only.

    python -m pytest -p tests.broker.through_package tests/broker/test_mt5.py tests/test_execution.py

Tests of what the package says without a terminal are left out: here it has one.
"""

from collections import Counter
from typing import Any

import pytest

from tests.broker import fake_mt5
from tests.broker.real_mt5 import RealMt5, library

fake_mt5.FakeMt5 = RealMt5  # before any test imports it
_calls = library().calls


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    alone = [item for item in items if "package" in getattr(item, "fixturenames", ())]
    config.hook.pytest_deselected(items=alone)
    items[:] = [item for item in items if item not in alone]


def pytest_sessionfinish(session: pytest.Session) -> None:
    library().stop()
    if hasattr(session.config, "workeroutput"):  # one of several processes
        session.config.workeroutput["through"] = dict(_calls)


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node: Any) -> None:
    _calls.update(Counter(node.workeroutput["through"]))


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    strange = _calls.pop("unspeakable", 0)
    terminalreporter.write_line(
        f"through the package: {_calls.total()} calls; past it: {strange} answers that no terminal can give"
    )
