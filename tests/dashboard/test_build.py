"""The built panel as the server hands it out. CI builds it again and compares, this needs no node."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from desk.api.app import STATIC, create_app
from desk.api.export import schema
from desk.context import open_context
from tests.dashboard.scenes import NOW, ROOT, StoppedClock

#: Names of XML vocabularies and the address in React's error messages. They are texts, nobody loads them.
TEXTS = {"http://www.w3.org", "https://react.dev"}


class Page(HTMLParser):
    """What a browser loads for a page, and what the Content-Security-Policy would keep it from running."""

    def __init__(self, text: str) -> None:
        super().__init__()
        self.links: list[str] = []
        self.refused: list[str] = []
        self.feed(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        found = dict(attrs)
        self.links += [link for name in ("src", "href") if (link := found.get(name)) is not None]
        self.refused += [f"{tag} {name}" for name in found if name == "style" or name.startswith("on")]
        if tag == "style" or (tag == "script" and "src" not in found):
            self.refused.append(tag)


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with open_context(tmp_path / "config" / "desk.toml", clock=StoppedClock(NOW)) as ctx:
        yield TestClient(create_app(ctx), base_url="http://127.0.0.1:8000")


def test_the_page_and_its_parts_come_from_the_server_itself(client: TestClient) -> None:
    answer = client.get("/")
    assert answer.status_code == 200
    assert answer.headers["content-security-policy"].startswith("default-src 'self'")
    page = Page(answer.text)
    assert page.refused == []
    kinds = {}
    for link in page.links:
        # relative, because Tailscale may serve the panel under a path of its own
        assert link.startswith("./")
        part = client.get(f"/{link.removeprefix('./')}")
        assert part.status_code == 200, link
        kinds[Path(link).suffix] = part.headers["content-type"].partition(";")[0]
    assert kinds == {".svg": "image/svg+xml", ".js": "text/javascript", ".css": "text/css"}


def test_the_build_holds_only_what_the_page_uses() -> None:
    """No source maps, and no bundles of earlier builds."""
    page = Page((STATIC / "index.html").read_text("utf-8"))
    files = {path.relative_to(STATIC).as_posix() for path in STATIC.rglob("*") if path.is_file()}
    assert files == {"index.html", *(link.removeprefix("./") for link in page.links)}


def test_nothing_in_the_build_points_outside() -> None:
    for path in STATIC.rglob("*.*"):
        text = path.read_text("utf-8")
        assert set(re.findall(r"https?://[\w.-]+", text)) <= TEXTS, path.name
        assert "sourceMappingURL" not in text, path.name
        if path.suffix == ".css":
            assert not re.search(r"@import|url\(", text), path.name


def test_the_types_of_the_panel_follow_the_api() -> None:
    kept = json.loads((ROOT / "dashboard" / "openapi.json").read_text("utf-8"))
    assert kept == json.loads(json.dumps(schema())), "run `npm run types` in dashboard, then build again"
