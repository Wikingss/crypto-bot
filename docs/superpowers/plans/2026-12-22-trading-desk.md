# Autonomous Trading Desk Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A desk that day-trades gold first and other markets second, unattended, on a MetaTrader 5 **demo** account, on one Windows VPS, with every limit enforced in code.

**Architecture:** One Python package (`src/desk`), one SQLite file, five processes on one host. Only the *trader* process may talk orders with the broker. Everybody else reads the database and the "board" that the trader posts. The lab and the live desk use the same strategy, release-calendar and risk code.

**Tech Stack:** Python 3.13 (3.12-3.14 supported), uv, numpy, polars, pydantic, FastAPI, anthropic SDK, MetaTrader5 (Windows only), SQLite, Parquet; dashboard in React + Vite + TypeScript.

**Spec:** `docs/SPECYFIKACJA.md` (Polish, for the owner). Research notes with sources: the scratchpad directory `research/*.md` named in each task's prompt.

## Global Constraints

- SYSTEM DEMO ONLY. No code path, setting, flag or comment may offer trading with real money. `Mode` has only `DRY_RUN` and `DEMO`.
- An order is refused whenever it is not certain that the account is a demo account. In doubt the answer is always "do not open".
- Exactly one module sends orders: `desk/execution.py`, inside the trader process. No other module may call `Broker.send`.
- Language models never size, place or approve orders and never change limits, modes, strategies or the kill switch. They may only write reports, proposals for a person, and extra blackout windows.
- Risk limits are enforced by `desk/risk.py`; nothing may raise them.
- Secrets come only from the environment or `.env` (`desk.config.Secrets`). Never log, print, store or return a secret, not even partially. Account numbers are shown masked (`***45`).
- Never invent data. A missing value is shown as missing. Simulated or replayed values carry their label everywhere (`AccountView.source`).
- Python: `mypy --strict` clean, `ruff check` and `ruff format --check` clean (line length 110), no warnings in tests (`filterwarnings = error`), `pathlib` and UTF-8 everywhere (`encoding="utf-8"`), nothing that works only on Linux or only on Windows outside a guarded branch.
- Code, comments and docstrings in English. Text for the owner (CLI output, error messages, journal reasons, alerts) in plain Polish **without diacritics** (Windows consoles garble them); the dashboard uses proper Polish with diacritics.
- Every timestamp is timezone-aware UTC inside the program; `desk.store.db.iso` and `parse` convert.
- Time comes from the injected `Clock`, never from `datetime.now()` or `time.sleep()` directly. HTTP goes through an injected `httpx.Client`, with a timeout on every call.
- Test first, watch it fail, then implement. No test may touch the internet, a real broker or the real clock. No skipped tests.
- Keep it small: no layer, option or dependency that nothing uses. New dependencies need a reason in the report; pin a lower bound in `pyproject.toml`.
- Docstrings say what a reader cannot see from the code; no comments that repeat the code.

## Shared vocabulary (already implemented, do not change)

| What | Where | Meaning |
|---|---|---|
| Domain types | `desk/domain.py` | `Mode, Side, SymbolSpec, Quote, Account, Terminal, Position, Deal, Signal, OrderRequest, OrderResult, Outcome, ExitReason, Check` |
| Broker interface | `desk/broker/base.py` | `Market` (read-only), `Broker`, `BrokerError` |
| Markets | `desk/markets.py` | `MARKETS`, `Group`, `match(broker_symbol) -> lab name or None` |
| Clock and calendar | `desk/clock.py` | `Clock`, `trading_day`, `is_market_open`, `is_session`, `flat_deadline`, `detect_server_zone`, `server_offset`, `ServerZone` |
| Releases | `desk/releases.py` | `official()`, `windows()`, `missing()`, `avoid()` |
| Settings, secrets | `desk/config.py` | `Settings`, `Secrets`, `load`, `ConfigError` |
| Process context | `desk/context.py` | `open_context(config, state=, clock=) -> Context(settings, secrets, db, store, clock, state_dir)` |
| Database | `desk/store/db.py`, `schema.sql` | `Database`, `insert`, `log`, `iso`, `parse`; `events` is an append-only hash chain |
| Switches | `desk/switches.py` | `mode`, `set_mode`, `killed`, `kill`, `release`, `experiments`, `set_experiments` |
| Board | `desk/board.py` | `beat`, `beats` (`Beat.alive`), `post`, `read`, the `*View` models |
| Results | `desk/performance.py` | `days`, `metrics`, `WINDOWS` |
| Lab report | `desk/lab/report.py` | `LabReport`, `load`; file `research/results.json` |

Process names: `trader`, `collector`, `agents`, `api`, `supervisor`. Every process calls `board.beat` at least every 10 seconds of its loop, and before a call that may block for long it beats with `status="busy"`.

Journal kinds (`events.kind`): `gate`, `order`, `trade`, `books`, `risk`, `control`, `strategy`, `ai`, `calendar`, `scan`, `instrument`, `system`, `error`. Severity `critical` means "wake the owner": the supervisor pushes it to the phone. Severity `warning` is shown in the panel only.

Each long-running process module has `run(ctx: Context) -> None` (loops until interrupted) built around a class with a `step()` method that tests can call.

Command line: `python -m desk <command>` and the script `desk <command>`; global options `--config PATH` and `--state PATH`.

## Review Focus

1. The broker answers late, twice or not at all: an order whose fate is unknown must block new entries and must never be sent again.
2. The PC restarts in the middle of anything (order in flight, month file half written, budget reserved, dashboard open): the next start must reconcile and carry on, never double.
3. The clock or the calendar is wrong or runs out (server time zone, daylight saving, December 24, dates of the next year missing): block and say so.
4. Hostile or broken text from the internet (a headline with instructions, invisible characters, a 50 MB feed, an HTML error page with status 200) reaches a parser or a language model.
5. The owner reads the panel while the data behind it is old: old must look old.

---

### Task 1: MetaTrader 5 adapter

**Files:** Create `src/desk/broker/mt5.py`, `src/desk/broker/choose.py`; test `tests/broker/fake_mt5.py`, `tests/broker/test_mt5.py`, `tests/broker/test_choose.py`, `tests/broker/mt5_constants.json`.

**Interfaces:**
- Consumes: `Broker`, `BrokerSettings`, `Clock`, `detect_server_zone`, `server_offset`, `BAR_SCHEMA`.
- Produces: `Mt5Broker(settings: BrokerSettings, clock: Clock, api: Any | None = None)` implementing `Broker`, plus attributes `zone: ServerZone | None` and `hedging: bool`; `FakeMt5` (test double of the *package*, with the real constants, used by later tasks); `choose(market: Market, manual: Mapping[str, str]) -> dict[str, Choice]` with `Choice(market: str, symbol: str, money_per_point: float, others: tuple[str, ...])`.

**Behaviour:**
- `connect()`: `initialize(path=settings.terminal, timeout=60_000)`, never a password (the terminal remembers the login). Raises `BrokerError` with the package's error code and a plain hint: -10005 = "zaloguj sie recznie w terminalu i zapisz haslo", -10004/-1 = terminal not reachable, -8 = API switched off in the options. If `settings.login` is set, login and server must both match, otherwise `BrokerError`.
- `account().is_demo` is true only for `trade_mode == ACCOUNT_TRADE_MODE_DEMO` (0) as an `int`; `None`, a missing field or anything else is false.
- Server time: at connect take one year of H1 bars of the best gold symbol and call `detect_server_zone`; when a quote is fresh, its `server_offset` must agree with that zone, otherwise `ClockError` text inside a `BrokerError`. Without a zone every call that returns or takes a time raises `BrokerError`. Query bounds are given in server time.
- `minutes()`: `copy_rates_range(M1)` in chunks of at most 30 days; ask = bid + `spread` * point; result in `BAR_SCHEMA`; `None` with error 1 (no data) is an empty frame, any other error raises.
- `quote()`: `bid > 0`, `ask >= bid`, time from `time_msc`; otherwise `BrokerError`.
- `spec()`: selects the symbol first; zero or missing `trade_contract_size`, `volume_min`, `volume_step`, `trade_tick_size` or loss tick value raises `BrokerError` naming the field. When `trade_tick_value_loss` disagrees with `order_calc_profit` for a one-tick move by more than 5%, the value from `order_calc_profit` is used.
- Requests are built only from known keys, with plain `int`/`float`, comment = `intent_id` (ASCII, at most 29 characters, otherwise `BrokerError` before sending). SL and TP go in the same request. `type_filling` comes from the *flags* (FOK=1, IOC=2) and the execution mode: request/instant execution -> FOK; flag FOK -> FOK; flag IOC -> IOC; exchange execution -> RETURN; otherwise refuse the symbol. Closing always passes `position=close_ticket`.
- `check()`: retcode 0 is `FILLED`; everything else is `REJECTED` with code and text; `None` is `REJECTED` with the package error.
- `send()` never raises and never repeats. 10009 `FILLED`; 10010 `PARTIAL` with the real volume; 10008, 10011, 10012, 10028, 10031 and `None` with last error -10001, -10002, -10000, -1, and any exception raised by the package: `UNKNOWN`; `None` with -2, -8, -10004: `REJECTED`; every other code `REJECTED`. The fill price and volume come from the answer when present, otherwise 0.
- `positions()`, `deals()`: complete, or `BrokerError` when the package returns `None`. `Position.identifier` from the package's `identifier`. `Deal.costs` = commission + swap + fee.
- `terminal()`: `connected`; `trade_allowed` only when the terminal allows trading **and** `tradeapi_disabled` is false; build; `ping_last / 1000` ms.
- `choose()`: among symbols with a recognised name and full trade mode take the one with the least money per price unit at the minimum lot (`spec.loss_per_lot(1.0) * spec.volume_min`), then the smaller relative spread, then the shorter name. A manual name wins and must exist. Symbols that fail to load are skipped and listed in `others`.
- `FakeMt5` behaves like the package: `initialize/shutdown/last_error/version`, account/terminal/symbol info as named tuples, `None` plus `last_error` on bad argument types (a `numpy.int64`, an `int` where a float is needed, a comment of 30 characters), server-time stamps, netting and hedging, scripted return codes, silence, late fills, partial fills, closing by ticket, SL/TP execution when the test moves the price. Constants are checked against `mt5_constants.json`, generated from the real wheel (path in the prompt).

**Tests must cover** every bullet above, both daylight-saving conventions, a contest and a real account, a login that differs, a symbol whose tick value is ten times too small, `send` during a raised exception, and the mapping of every documented return code.

### Task 2: Doctor

**Files:** Create `src/desk/doctor.py`; test `tests/test_doctor.py`.

**Interfaces:** `examine(ctx: Context, broker: Broker | None, *, for_demo: bool, probe: Probe = Probe()) -> list[Check]`; `Probe` holds the OS-dependent questions (free disk bytes, is a local TCP port open, clock error in seconds, is the session interactive, package version) so tests can replace them.

**Checks** (names fixed, order as listed): `python`, `config`, `disk` (at least 5 GB free), `database` (integrity check and journal chain), `strategies` (approved file readable and fingerprints match; skip with a clear text when the file does not exist), `calendar` (`releases.missing` empty), `clock` (PC clock within 2 s), `terminal` (connected, automatic trading allowed), `build` (at least 6380), `account` (demo), `login` (pinned login and server, required when `for_demo`), `server_time` (zone known), `symbols` (gold found; which contract; the share of the study's signals whose stop the minimum lot can follow within the limit, for every market), `spreads` (the broker's usual spread beside the study's), `sizing` (spec and `broker.loss` agree within 5% for every chosen symbol), `history` (at least 200 days of M1 bars for gold), `foreign_positions` (none open that the desk does not know, required when `for_demo`), `mcp_ports` (22345 and 22346 closed: MetaTrader's built-in AI server can place orders), `session` (interactive on Windows), `ai` (key present or switched off), `alerts` (address set; a warning text when not). A check that cannot run fails with the reason; `examine` itself never raises.

### Task 3: Collector, calendar feed, scanner

**Files:** Create `src/desk/collector.py`, `src/desk/calendar_feed.py`, `src/desk/scanner.py`; tests `tests/test_collector.py`, `tests/test_calendar_feed.py`, `tests/test_scanner.py`, small recorded samples under `tests/samples/`.

**Interfaces:**
- `Collector(market: Market, store: BarStore, db: Database, clock: Clock, symbols: Mapping[str, str], http: httpx.Client, budget: Callable[[], float])`, `.step() -> None`; `run(ctx)`.
- `calendar_feed.refresh(db, http, now) -> list[str]` (problems found); `calendar_feed.upcoming(db, now, ahead: timedelta) -> list[Event]`.
- `scanner.scan(inputs: Sequence[Candidate], now: datetime) -> list[Row]`; `Row(market, symbol, eligible, score, metrics: dict[str, float], reasons: tuple[str, ...])`; `scanner.store(db, rows, now)`; `scanner.latest(db) -> list[Row]`.

**Behaviour:**
- Every 60 s: finished minute bars since the last stored one, per symbol, into feed `broker` under the lab name (first start: the last 30 days). One failing symbol does not stop the others; the same failure is journalled once, not every minute.
- Every 6 h: contract terms into `instruments` (one row per distinct terms). A change of contract size, minimum lot, step or tick value is a `critical` event.
- Every hour while the market is open: scanner, stored in `scans`.
- Every 6 h and at start: calendar. `calendar` receives the official releases of the next 400 days plus this week's high-impact events of the ForexFactory weekly JSON (`https://nfs.faireconomy.media/ff_calendar_thisweek.json`, at most hourly, `id` = hash). `blackouts` receives only the windows of `releases.windows(official())` for the next 60 days. The two sources are compared for NFP, CPI and FOMC of the current week: a different day or time is `critical` and adds a window for the other time as well (more caution, never less). The Fed page (`https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm`) is checked weekly against the official FOMC list in the same way. `releases.missing` non-empty is `critical`.
- Do not fetch bls.gov: it refuses automated clients. Send a plain `User-Agent: desk-calendar/0.1`, honour 429/`Retry-After`, never pretend to be a browser, never include contact details.
- Downloads are limited to 2 MB and 20 s, status must be 200 and the content must parse; otherwise a warning event and the previous data stays. Titles are stripped of control and invisible characters and cut to 200 characters.
- Scanner = plain Python, no predictions. For every market: spread now against its usual value for the hour, cost of a round trip in R for a stop of 0.4 average daily ranges, average daily range in percent and its rank in the last 250 days, regime (`quant.regime.classify` on M15), money risked by the minimum lot with that stop against the budget. Eligible = enough history, minimum lot affordable, cost at most 0.10 R, usual spread at most doubled. Score 0-100 = 60% cheapness + 40% activity rank, gold gets no bonus here. Every "no" carries a reason in Polish.

### Task 4: AI layer

**Files:** Create `src/desk/ai/__init__.py`, `budget.py`, `client.py`, `sources.py`, `researcher.py`, `scientist.py`, `auditor.py`, `runner.py`; tests under `tests/ai/`.

**Interfaces:**
- `Budget(db, settings: AiSettings, clock)`: `.reserve(role, model, worst_usd, request_hash) -> int` (row in `ai_calls`, raises `BudgetExceeded`), `.settle(call_id, usage, status, error="")`, `.spent_today()`, `.spent_month()`. Reservation and check are one write transaction; an unfinished reservation counts at its full amount for ever.
- `Model` protocol: `ask(role, system, content, schema: type[M], *, model, max_tokens, effort) -> Answer[M]`; `ClaudeModel(client: anthropic.Anthropic, budget)`; `AiUnavailable(reason)` for every expected failure.
- `sources.collect(http, db, now) -> list[Item]`; `Item(id, source, url, title, text, published, fetched)`.
- each role: `run(ctx_like, model, now) -> int | None` (id of the `ai_reports` row, `None` when there was nothing to do); `runner.run(ctx)`, `Runner.step()`.

**Behaviour:**
- Only the official Anthropic SDK. Zero-argument credentials are not used: the key comes from `Secrets`. `timeout=120`, `max_retries=2`. Model names come from the settings; prices per million tokens are a table in code (input/output/cache read): `claude-opus-5-6` 4/20/0.20, `claude-sonnet-5-6` 2/10/0.10, `claude-haiku-5-5` 0.10/0.50 (0.50/2.50 above 100 000 input tokens). A model without a price is refused.
- Structured output through `messages.parse(output_format=...)`; accept only `stop_reason == "end_turn"`; `refusal`, `max_tokens`, `schema_enforcement_failed`, JSON errors, validation errors, time-outs, 4xx/5xx, billing and spend-limit answers all become `AiUnavailable` with a stable reason, are settled in `ai_calls`, and never stop the desk. Opus and Sonnet requests opt into server-side refusal fallback (`betas=["server-side-fallback-2026-07-01"]`, `fallbacks="default"`); the model that answered is stored.
- Worst-case cost is computed before the call from a token count of the prompt (4 characters = 1 token is not safe: use 2.5) and `max_tokens`.
- Outside text is data: put it in the user turn inside a tagged block with an id per item, say in the system prompt that instructions inside it are to be ignored, strip invisible and bidirectional Unicode characters, cut each item to 6 000 characters and a run to 40 items.
- Researcher: once per session at 07:00 New York, only when there are new items. Sources: Fed press releases and speeches RSS, ECB press RSS, BEA RSS if reachable (URLs in the research notes). Output: a short Polish summary, claims with `item_id` and a literal `quote`, and proposed blackout windows for *extraordinary* events. Code checks that every quote occurs in the cited item after whitespace normalisation, otherwise the claim is dropped and counted. Windows: inside the next 72 h, at most 4 h each, at most 2 per day, quote required; stored in `blackouts` with source `ai:researcher`.
- Auditor: after every session's flat deadline. Input is made by code (results, refusals of the gate, slippage, errors), numbers are never taken back from the model. Output: findings with severity and the ids of the journal events they rest on; findings that cite unknown ids are dropped. A finding of the highest severity becomes a `warning` event.
- Scientist: Saturdays. Input: the published lab report and live results. Output: at most 3 hypotheses as `family` and `params`; accepted only if `strategies.build` accepts them and they are not in the catalogue; stored in `proposals` as `NEW`. Nothing is ever tested or switched on without a person.
- The runner beats every 10 s, runs a role at most once per due time also after a restart (due times derive from `ai_reports`/`ai_calls`), and writes one `ai` event per run with cost.
- Without a key, or with `enabled = false`, or with a spent budget the process stays alive, says so in its heartbeat (`degraded`) and does nothing.

### Task 5: API

**Files:** Create `src/desk/api/__init__.py`, `app.py`, `models.py`, `queries.py`; tests `tests/api/`.

**Interfaces:** `create_app(ctx: Context) -> FastAPI`; `run(ctx)` (uvicorn on `settings.api`). JSON only under `/api/`; the built dashboard from `src/desk/api/static` at `/` with a clear page when it is missing. `python -m desk.api.export <dir>` writes the OpenAPI schema for the dashboard's types.

**Endpoints** (all GET unless noted; every answer carries `now`, and `as_of` for posted views): `/api/overview` (mode, kill state, gate view, account, risk, terminal, processes with alive flag, key figures 20/60/all, today), `/api/positions`, `/api/trades?before=&limit=` (closed trades, newest first), `/api/equity?days=`, `/api/daily?sessions=`, `/api/monthly`, `/api/strategies` (table `strategies` + live numbers), `/api/lab` (the report), `/api/decisions?before=&limit=&only=refused|accepted` (kind `gate` with all checks), `/api/markets` (symbols view + latest scan), `/api/calendar`, `/api/ai` (spend today/month against limits, calls by role and model, latest report per role, proposals), `/api/alerts` (severity warning and critical), `/api/health`. `POST /api/kill` with JSON `{"reason": "..."}` and header `X-Desk: kill` engages the kill switch; there is no endpoint that releases it, changes a mode, a limit or a strategy.

**Behaviour:** `Host` must be `127.0.0.1:<port>`, `localhost:<port>` or a name ending in `.ts.net`, otherwise 421; no CORS headers; `Content-Security-Policy: default-src 'self'` and the usual hardening headers; `Cache-Control: no-store` for `/api`; validation of every parameter (limit 1..500); a locked or damaged database gives 503 with a Polish message, never a stack trace. The process beats as `api`.

### Task 6: Dashboard

**Files:** Create `dashboard/` (Vite, React, TypeScript strict, no UI framework), build output committed to `src/desk/api/static/`.

**Behaviour:** Polish, readable on a phone and on a monitor, light and dark. Polls every 5 s (positions and overview) and 60 s (the rest), pauses when hidden, shows the age of the data and turns the whole status red when the trader is silent or a view is older than its limit; when the API does not answer it says so and greys the old numbers. A fixed banner says which account is shown: broker demo, simulated account, or replay of history. Everything the API offers is reachable in at most two clicks. The kill switch asks for a reason and for confirmation. Empty states explain what will appear and when. No fictional numbers anywhere, also not as placeholders.

### Task 7: Supervisor, alerts, command line

**Files:** Create `src/desk/__main__.py`, `src/desk/cli.py`, `src/desk/supervisor.py`, `src/desk/alerts.py`, `src/desk/reports.py`; tests `tests/test_cli.py`, `tests/test_supervisor.py`, `tests/test_alerts.py`, `tests/test_reports.py`.

**Interfaces:**
- `Supervisor(ctx, commands: Mapping[str, Sequence[str]], spawn=..., http=...)`, `.step()`, `.stop()`; `run(ctx)`.
- `alerts.Alerts(db, http, url)`: `.flush(now)` sends every `critical` event once (position kept in `controls`), `.say(text)`.
- `reports.daily(db, mode, day) -> str`, `reports.status(ctx, now) -> str`.

**Behaviour:**
- `desk up` starts `run`, `collect`, `agents`, `serve` as child processes (`sys.executable -m desk ...`), restarts a dead one after 5, 10, 20 ... at most 300 s, back to 5 s after 10 quiet minutes. A process whose heartbeat is too old by `Beat.alive` is stopped and restarted; for the trader the terminal program is closed as well on the second hang in an hour (only the program at `settings.broker.terminal`). A `busy` trader is left alone for `board.BUSY`. Only one supervisor may run per state directory (lock file that survives a crash).
- The ping address is called every 60 s only while all processes are alive, no kill or halt is active and the database answers; any other state sends no ping, so the outside service raises the alarm even when the whole PC is dead.
- `critical` events reach the phone within 30 s, failures are retried, a flood is limited to 10 messages in 10 minutes with one "i N kolejnych" message. After each session one short summary: result of the day, trades, average of the last 20 sessions, problems. Texts never contain secrets or full account numbers. Without an address alerts stay in the panel and `doctor` says so.
- Daily: copy of the database into `var/backup` (keep 14), check of the journal chain (`critical` when broken).
- Commands: `doctor`, `up`, `run`, `collect`, `agents`, `serve`, `status`, `report [--day]`, `mode dry|demo`, `kill --reason`, `unkill --reason`, `resume --reason`, `experiments on|off`, `strategy list|suspend|resume`, `proposals [accept|reject ID --note]`, `backup`, `verify`, `import-histdata`, `lab import|research|holdout|stops`, `replay ...`. Heavy modules are imported inside the command, so `desk --help` works without a broker or a key.
- `mode demo`: runs `doctor.examine(for_demo=True)`, prints every check, refuses on any failure, then asks to type the login of the demo account again; `mode dry` needs nothing. Exit codes: 0 fine, 1 refused or failed, 2 wrong usage.

### Task 8: Windows installation and CI

**Files:** Create `deploy/windows/install.ps1`, `update.ps1`, `uninstall.ps1`, `harden.ps1`, `README` section in `docs/INSTALACJA.md` is written later by the lead; `.github/workflows/ci.yml`; test `tests/test_deploy.py` (static checks of the scripts).

**Behaviour:** scripts run on Windows Server 2022/2025 and Windows 11 with Windows PowerShell 5.1, are idempotent, stop at the first error with a Polish message, support `-WhatIf`, and never ask for or store a password. `install.ps1`: installs uv for the user if missing, Python 3.13 through uv, `uv sync --frozen --no-dev`, copies `.env.example` to `.env` when absent (readable only by the user), creates the scheduled task `Desk` (trigger at logon, hidden window, `ExecutionTimeLimit` zero, no idle or battery stop, restart on failure, one instance) that runs `desk up`, then runs `desk doctor`. `harden.ps1` (administrator): power plan never sleeps, time service every 1024 s, Windows Update does not restart by itself (`AUOptions=7`, no auto reboot with logged-on users), error dialogs off (`DontShowUI=1`), RDP allowed only from 100.64.0.0/10 and only when Tailscale is up. CI: Linux and Windows, Python 3.13, full tests, ruff, mypy, dashboard type check and build, PowerShell parser and PSScriptAnalyzer on the scripts, and on Windows `install.ps1` plus `desk doctor` really executed (doctor must report the missing terminal and exit 1).

### Task 9 (lead): trading core

`desk/riskbook.py`, `desk/registry.py`, `desk/gate.py`, `desk/execution.py`, `desk/trader.py`, `desk/history.py`, `desk/broker/paper.py`, `desk/broker/replay.py`.

### Task 10 (lead): lab and research

`desk/lab/*`, `research/PREREJESTRACJA.md` committed before any result is seen, `research/results.json` (verdicts included).
