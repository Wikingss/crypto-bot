/** Answers of the API for tests: a normal Tuesday at 10:00 in New York, 16:00 in Warsaw. */

import type { Body, Schemas } from "../api";

export const NOW = "2027-01-05T15:00:00Z";
export const T = Date.parse(NOW);

export const before = (seconds: number) => new Date(T - seconds * 1000).toISOString();
export const seen = (age = 3, stale = age > 60) => ({ as_of: before(age), age_seconds: age, stale });

export const figures = (changes: Partial<Schemas["Figures"]> = {}): Schemas["Figures"] => ({
  sessions: 20,
  trades: 31,
  net: 83,
  daily_mean: 4.15,
  win_rate: 0.45,
  profit_factor: 1.3,
  expectancy: 2.68,
  expectancy_r: 0.13,
  max_drawdown: 41.2,
  best_day: 38.1,
  worst_day: -19.7,
  ...changes,
});

const LABELS = {
  trader: "handel",
  collector: "zbieranie notowań",
  agents: "agenci AI",
  api: "panel",
  supervisor: "nadzorca",
};

export const process = (
  name: Schemas["ProcessName"],
  changes: Partial<Schemas["Process"]> = {},
): Schemas["Process"] => ({
  name,
  label: LABELS[name],
  alive: true,
  status: "ok",
  detail: "",
  as_of: before(4),
  age_seconds: 4,
  pid: 4242,
  ...changes,
});

/** Never reported, as on a computer where the desk was only just installed. */
export const NEVER = { alive: false, status: null, as_of: null, age_seconds: null, pid: null } as const;

type Overview = Body<"/api/overview">;

export const overview = (changes: Partial<Overview> = {}): Overview => ({
  now: NOW,
  origin: { mode: "DRY_RUN", source: "paper", currency: "USD" },
  kill: { engaged: false, reason: null, since: null, actor: null },
  gate: { ...seen(), mode: "DRY_RUN", open: true, blocked_by: [] },
  account: {
    ...seen(),
    source: "paper",
    server: "symulacja",
    login: "***00",
    currency: "USD",
    balance: 1018.7,
    equity: 1031.2,
    margin_free: 990,
    beyond: 0,
    is_demo: true,
    hedging: true,
  },
  risk: {
    ...seen(),
    halted: "",
    per_trade: 2.5,
    open_risk: 2,
    open_limit: 10,
    day_start: 1000,
    over: "",
    day_worst: -16.7,
    day_limit: 20,
    peak: 1040,
    drawdown_worst: 23.3,
    drawdown_limit: 100,
    trades_today: 2,
    trades_limit: 6,
    positions: 1,
    positions_limit: 3,
    risky: false,
  },
  terminal: { ...seen(), connected: true, trade_allowed: true, build: 5000, ping_ms: 24 },
  processes: [
    process("trader"),
    process("collector"),
    process("agents"),
    process("api"),
    process("supervisor"),
  ],
  today: {
    day: "2027-01-05",
    session: true,
    market_open: true,
    flat_by: "2027-01-05T21:55:00Z",
    net: 18.7,
    trades: 1,
    open_profit: 12.5,
  },
  last_20: figures(),
  last_60: figures({ sessions: 60, daily_mean: 2.1 }),
  total: figures({ sessions: 87, daily_mean: 1.8 }),
  problems: [],
  ...changes,
});

/** The same desk with the trader silent for so many seconds, and its last views as old as that. */
export const silent = (age: number): Overview => {
  const base = overview();
  const old = seen(age, true);
  return overview({
    processes: base.processes.map((p) =>
      p.name === "trader" ? { ...p, alive: false, as_of: before(age), age_seconds: age } : p,
    ),
    account: { ...base.account!, ...old },
    gate: { ...base.gate!, ...old },
    risk: { ...base.risk!, ...old },
    terminal: { ...base.terminal!, ...old },
    today: { ...base.today, open_profit: null },
    problems: [`Proces „handel” milczy od ${Math.floor(age / 60)} min.`],
  });
};

/** A demo account whose terminal lost the broker: only the terminal and the gate still speak. */
export const cutOff = (age: number, changes: Partial<Overview> = {}): Overview => {
  const base = overview();
  const old = seen(age);
  const trouble = "terminal nie ma polaczenia z serwerem brokera";
  const names = ["rachunek", "limity ryzyka", "pozycje", "notowania"];
  return overview({
    origin: { mode: "DEMO", source: "mt5", currency: "USD" },
    account: { ...base.account!, ...old, source: "mt5", server: "Broker-Demo", login: "***45" },
    risk: { ...base.risk!, ...old },
    gate: { ...seen(), mode: "DEMO", open: false, blocked_by: [trouble] },
    terminal: { ...seen(), connected: false, trade_allowed: false, build: 0, ping_ms: 0 },
    today: { ...base.today, open_profit: old.stale ? null : 12.5 },
    processes: base.processes.map((p) =>
      p.name === "trader" ? { ...p, status: "degraded", detail: trouble } : p,
    ),
    problems: old.stale ? names.map((n) => `Dane „${n}” są sprzed ${Math.floor(age / 60)} min.`) : [],
    ...changes,
  });
};
