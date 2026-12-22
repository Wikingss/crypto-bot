"""What the researcher reads: announcements from the publishers themselves, reduced to plain text.

Everything that comes from outside is data and may be hostile. It is made short, visible and harmless
here, before anything else sees it. Texts go to a model only through `clean`.
"""

from __future__ import annotations

import hashlib
import html
import re
import time
import unicodedata
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime

import httpx

from desk.ai.client import AiUnavailable
from desk.store.db import Database, dumps

MAX_ITEMS = 40
#: Longest item: title and text together.
MAX_ITEM = 6000
_MAX_TITLE = 300
_MAX_LINK = 500
#: Older announcements are no news. The longest break between two sessions is five days.
_MAX_AGE = timedelta(days=7)

_AGENT = "desk-news/0.1"
_MAX_BYTES = 2 * 1024 * 1024
#: Longest wait for the next piece, and the age at which the body of an answer is given up. Nothing limits
#: headers that come drop by drop: then the supervisor ends the process, because it has been silent.
_WAIT, _MAX_SECONDS = 5.0, 15.0


@dataclass(frozen=True, slots=True)
class Feed:
    name: str
    url: str
    domain: str
    """Links of its items are kept only when they lead here."""


FEEDS = (
    Feed("Fed", "https://www.federalreserve.gov/feeds/press_all.xml", "federalreserve.gov"),
    Feed("Fed", "https://www.federalreserve.gov/feeds/speeches.xml", "federalreserve.gov"),
    Feed("EBC", "https://www.ecb.europa.eu/rss/press.xml", "ecb.europa.eu"),
    Feed("BEA", "https://apps.bea.gov/rss/rss.xml", "bea.gov"),
)


@dataclass(frozen=True, slots=True)
class Item:
    id: str
    """Made from the content, so the same announcement has the same number on every day."""
    source: str
    url: str
    """Empty when the link did not lead to the publisher."""
    title: str
    text: str
    """Empty when it only repeats the title, as most items of the Fed do."""
    published: datetime | None
    fetched: datetime


class _Unusable(Exception):
    """Why an answer is of no use, in words for the journal; never the words of the server."""


def collect(
    http: httpx.Client, db: Database, now: datetime, *, timer: Callable[[], float] = time.monotonic
) -> list[Item]:
    """Announcements that no report has used yet, newest first.

    A source that fails is journalled and left out. When all of them fail, the day is not quiet but
    unknown, and that is an error.
    """
    known = {
        row["id"]
        for row in db.query(
            "SELECT json_extract(source.value, '$.id') AS id"
            " FROM ai_reports, json_each(ai_reports.sources) AS source WHERE role = 'researcher'"
        )
    }
    found: dict[str, Item] = {}
    failed: dict[Feed, str] = {}
    for feed in FEEDS:
        try:
            items = _read(feed, _download(http, feed.url, timer), now)
        except _Unusable as exc:
            failed[feed] = str(exc)
            continue
        for item in items:
            if item.id not in known and (item.published is None or now - item.published <= _MAX_AGE):
                found.setdefault(item.id, item)
    if len(failed) == len(FEEDS):
        raise AiUnavailable("sources", "; ".join(dict.fromkeys(failed.values())))
    for feed, reason in failed.items():
        text = f"zrodlo {feed.name} ({feed.url.rsplit('/', 1)[-1]}) pominiete: {reason}"
        db.log("agents", "ai", {"message": text}, now=now, ref="sources", severity="warning")
    return sorted(found.values(), key=lambda i: i.published or now, reverse=True)[:MAX_ITEMS]


def _download(http: httpx.Client, url: str, timer: Callable[[], float]) -> bytes:
    headers = {"User-Agent": _AGENT, "Accept-Encoding": "identity"}
    begun, body = timer(), bytearray()
    try:
        with http.stream("GET", url, headers=headers, follow_redirects=False, timeout=_WAIT) as answer:
            if answer.status_code != httpx.codes.OK:
                raise _Unusable(f"kod {answer.status_code}")
            for piece in answer.iter_raw():  # raw: a small answer that unpacks to gigabytes stays small
                body += piece
                if len(body) > _MAX_BYTES:
                    raise _Unusable("odpowiedz ma wiecej niz 2 MB")
                if timer() - begun > _MAX_SECONDS:
                    raise _Unusable("pobieranie trwa zbyt dlugo")
    except httpx.HTTPError as exc:
        raise _Unusable(f"brak polaczenia, {type(exc).__name__}") from exc
    return bytes(body)


class _NoDefinitions(ET.TreeBuilder):
    """A document type may define texts that grow without end, and no feed needs one."""

    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise _Unusable("odpowiedz nie jest kanalem RSS")


def _read(feed: Feed, body: bytes, now: datetime) -> list[Item]:
    try:
        parser = ET.XMLParser(target=_NoDefinitions())  # noqa: S314 - definitions are refused above
        root = ET.fromstring(body, parser)  # noqa: S314
    except (ET.ParseError, LookupError, ValueError) as exc:
        raise _Unusable("odpowiedz nie jest kanalem RSS") from exc
    if root.tag != "rss":
        raise _Unusable("odpowiedz nie jest kanalem RSS")
    items = []
    for entry in root.iterfind("channel/item"):
        title = clean(entry.findtext("title", ""), _MAX_TITLE)
        if not title:
            continue
        text = clean(entry.findtext("description", ""), MAX_ITEM - _MAX_TITLE)
        text = "" if text == title else text
        url = _link(entry.findtext("link", "").strip(), feed.domain)
        number = hashlib.sha256(dumps([title, text, url]).encode()).hexdigest()[:8]
        published = _date(entry.findtext("pubDate", "").strip())
        items.append(Item(f"{feed.name.lower()}-{number}", feed.name, url, title, text, published, now))
    return items


def _link(text: str, domain: str) -> str:
    try:
        url = httpx.URL(text)
    except (httpx.InvalidURL, ValueError):
        return ""
    link, official = str(url), url.scheme == "https" and f".{url.host}".endswith(f".{domain}")
    return link if official and len(link) <= _MAX_LINK else ""  # not the text: this one has plain signs only


def _date(text: str) -> datetime | None:
    try:
        moment = parsedate_to_datetime(text)
        return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).astimezone(UTC)
    except (ValueError, TypeError, OverflowError):
        return None


_TAG = re.compile(r"<[a-zA-Z/!?][^<>]*>")  # "< 2% and > 1%" is not a tag
#: Short ones only: a number with thousands of digits makes `html.unescape` raise an error.
_ENTITY = re.compile(r"&#?[0-9a-zA-Z]{1,32};")
#: One spelling for signs that come in many, so that a model can repeat a sentence literally. No angle
#: brackets are left: they mark the places of the data in a prompt.
_PLAIN = str.maketrans(
    {
        **dict.fromkeys("\u2018\u2019\u201a\u201b", "'"),
        **dict.fromkeys("\u201c\u201d\u201e\u201f", '"'),
        **dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-"),
        "\u2026": "...",
        "<": "\u2039",
        ">": "\u203a",
    }
)
#: Drawn as nothing, although Unicode counts them as letters, marks or symbols.
_BLANK = frozenset("\u034f\u115f\u1160\u17b4\u17b5\u180b\u180c\u180d\u180f\u2800\u3164\uffa0") | {
    chr(code) for code in (*range(0xFE00, 0xFE10), *range(0xE0100, 0xE01F0))
}


def clean(text: str, limit: int) -> str:
    """The text as a person would see it, on one line, without markup and hidden characters."""
    plain = _ENTITY.sub(lambda e: html.unescape(e[0]), _TAG.sub(" ", text)).translate(_PLAIN)
    spaced = "".join(" " if c.isspace() else c for c in plain)
    seen = "".join(c for c in spaced if unicodedata.category(c)[0] != "C" and c not in _BLANK)
    return " ".join(unicodedata.normalize("NFC", seen).split())[:limit].rstrip()


def plain(text: str) -> str:
    """The same words in signs that a Windows console can show."""
    letters = unicodedata.normalize("NFKD", text.replace("ł", "l").replace("Ł", "L"))
    return letters.encode("ascii", "ignore").decode("ascii")
