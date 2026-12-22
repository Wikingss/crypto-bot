/** What the codes of the program are called in Polish. A code that is not listed here is shown as it is. */

import type { Schemas } from "./api";
import { inWarsaw } from "./clock";
import { commas, number } from "./numbers";

type Words<K extends string> = Record<K, string>;

export const SOURCE: Record<Schemas["Source"], { name: string; meaning: string }> = {
  paper: { name: "Symulacja", meaning: "pieniądze na niby, notowania prawdziwe" },
  mt5: { name: "Rachunek demo", meaning: "u brokera, pieniądze na niby" },
  replay: { name: "Odtwarzanie historii", meaning: "to dzieje się na dawnych notowaniach, a nie teraz" },
};

export const MODE: Words<Schemas["Mode"]> = { DRY_RUN: "symulacja", DEMO: "rachunek demo" };

export const side = (value: number) => (value > 0 ? "kupno" : "sprzedaż");

export const EXIT: Words<Schemas["ExitReason"]> = {
  STOP: "stop loss",
  TARGET: "cel zysku",
  TIME: "minął czas",
  END_OF_DAY: "koniec dnia",
  SIGNAL: "sygnał odwołany",
  KILL: "zatrzymanie handlu",
  BROKER: "zamknięte poza systemem",
};

export const STATE: Words<Schemas["IntentState"]> = {
  PENDING: "przygotowane, niewysłane",
  SENT: "wysłane, bez odpowiedzi",
  UNKNOWN: "los zlecenia nieznany",
  OPEN: "pozycja otwarta",
  CLOSING: "trwa zamykanie",
  CLOSED: "pozycja zamknięta",
  REJECTED: "odrzucone przez brokera",
  ABANDONED: "porzucone, niewysłane",
};

export const OUTCOME: Words<Schemas["Outcome"]> = {
  FILLED: "zrealizowane",
  PARTIAL: "zrealizowane częściowo",
  REJECTED: "odrzucone",
  UNKNOWN: "broker nie potwierdził",
};

export const REGIME: Words<Schemas["Regime"]> = {
  MIXED: "bez kierunku",
  RANGING: "ruch w bok",
  TREND_UP: "trend w górę",
  TREND_DOWN: "trend w dół",
  HIGH_VOLATILITY: "duże wahania",
  LOW_VOLATILITY: "małe wahania",
};

export const STATUS: Words<Schemas["StrategyStatus"]> = {
  APPROVED: "dopuszczona",
  EXPERIMENT: "na\u00a0próbę",
  SUSPENDED: "wstrzymana",
  RESEARCH: "tylko w badaniach",
  RETIRED: "wycofana",
};

export const VERDICT: Words<Schemas["Trial"]["verdict"]> = {
  APPROVED: "dopuszczona",
  EXPERIMENT: "na próbę",
  REJECTED: "odrzucona",
};

export const WEIGHT: Words<Schemas["Weight"]> = { high: "ważne", medium: "do sprawdzenia", low: "drobiazg" };

export const PROPOSAL: Words<Schemas["ProposalStatus"]> = {
  NEW: "czeka na decyzję",
  ACCEPTED: "przyjęta",
  REJECTED: "odrzucona",
};

export const PROCESS: Words<Schemas["ProcessStatus"]> = {
  ok: "działa",
  busy: "w trakcie dłuższej pracy",
  degraded: "działa częściowo",
  error: "zgłasza błąd",
};

const named = (words: Record<string, string>) => (code: string) => words[code] ?? code;

/** Ideas behind the strategies, as the lab wrote them down before the tests. */
export const FAMILY: Record<string, { name: string; idea: string }> = {
  noise: {
    name: "Silny ruch dnia",
    idea: "Ruch większy niż zwykle o tej godzinie często trwa dalej. Kończy, gdy cena wraca w zwykły zakres, a najpóźniej z końcem sesji.",
  },
  breakout: { name: "Wybicie z zakresu", idea: "Cena wychodzi z zakresu sprzed sesji i idzie dalej." },
  pullback: { name: "Cofnięcie w trendzie", idea: "Dołączenie do silnego trendu po krótkim cofnięciu." },
  fade: {
    name: "Powrót do średniej",
    idea: "Po wychyleniu cena wraca, ale tylko w spokojnym rynku bocznym.",
  },
  hours: { name: "Pora dnia", idea: "Niektóre godziny mają trwały kierunek." },
  late: { name: "Końcówka dnia", idea: "Kierunek dnia trwa także w ostatniej półgodzinie." },
  fix: {
    name: "Fixing w Londynie",
    idea: "Dolar zachowuje się inaczej przed fixingiem w Londynie i po nim.",
  },
  trend: { name: "Trend godzinowy", idea: "Podążanie za trendem na świecach godzinowych, bez celu zysku." },
};

const plain = (value: unknown) =>
  typeof value === "number" ? number(value, value % 1 ? 2 : 0) : String(value);
const one = (words: Record<string, string>) => (value: unknown) => words[String(value)] ?? String(value);

/** What a setting of a strategy means, for each value that the lab may give it. */
const SETTINGS: Record<string, (value: unknown) => string> = {
  allow: one({
    BOTH: "kupno i sprzedaż",
    LONG: "tylko kupno",
    DRIFT: "tylko w stronę ruchu ostatnich 120 dni",
  }),
  anchor: one({ LDN: "dzień od 8:00 w Londynie", NY: "dzień od 9:30 w Nowym Jorku" }),
  band: (value) => `ruch ponad ${plain(value)} zwykłego`,
  hours: one({ ASIA: "tylko nocą", ALL: "przez całą dobę" }),
  lookback: (value) => `na podstawie ${plain(value)} dni`,
  phase: one({ before: "przed fixingiem", after: "po fixingu" }),
  reward: (value) => (value === 0 ? "bez celu zysku" : `cel zysku ${plain(value)} R`),
  session: one({ LDN: "sesja w Londynie", NY: "sesja w Nowym Jorku" }),
  squeeze: (value) =>
    value === 1 ? "po każdym zakresie" : `gdy zakres był wąski (najniższe ${plain(Number(value) * 100)}%)`,
  strength: (value) => `siła trendu od ${plain(value)}`,
  t_min: (value) => `istotność od ${plain(value)}`,
  threshold: (value) => (value === 0 ? "po każdym ruchu" : `po ruchu od ${plain(value)} zwykłego dnia`),
  z: (value) => `wychylenie od ${plain(value)} odchylenia`,
};

export const settings = (params: object) =>
  Object.entries(params)
    .map(([name, value]) => SETTINGS[name]?.(value) ?? `${name} ${plain(value)}`)
    .join(", ") || "zwykłe";

/** Names of strategies begin with their family: noise-136f-indices. */
export const strategy = (id: string | null) => (id ? (FAMILY[id.split("-")[0] ?? ""]?.name ?? id) : "—");

const MARKETS: Record<string, string> = {
  XAUUSD: "Złoto",
  XAGUSD: "Srebro",
  SPXUSD: "S&P\u00a0500",
  NSXUSD: "Nasdaq\u00a0100",
  GRXEUR: "DAX",
};

/** The market's everyday name; pairs of currencies are read as pairs. */
export const market = (code: string | null, symbol = "") =>
  code ? (MARKETS[code] ?? code.replace(/^([A-Z]{3})([A-Z]{3})$/, "$1/$2")) : symbol;

export const GROUP: Words<Schemas["Group"]> = {
  GOLD: "złoto",
  SILVER: "srebro",
  INDICES: "indeksy",
  FX: "waluty",
};
export const group = named(GROUP);

export const impact = named({ High: "duża", Medium: "średnia", Low: "mała", Holiday: "święto" });

export const release = named({
  NFP: "raport z rynku pracy USA",
  CPI: "inflacja w USA",
  FOMC: "decyzja Fed o stopach",
});

export const origin = named({
  official: "kalendarz programu",
  "ai:researcher": "agent czytający wiadomości",
  "ai:scientist": "agent od pomysłów",
  forexfactory: "ForexFactory",
  fed: "Fed",
});

export const actor = named({
  cli: "polecenie na serwerze",
  egzekucja: "wysyłanie zleceń",
  ryzyko: "limity ryzyka",
  trader: "handel",
  collector: "zbieranie notowań",
  agents: "agenci AI",
  api: "panel",
  supervisor: "nadzorca",
});

/** By the code of a switch and its value, or by the code alone where the value tells a person nothing. */
const SWITCHES: Record<string, string> = {
  "kill on": "Handel zatrzymany wyłącznikiem",
  "kill off": "Wyłącznik zwolniony, handel dozwolony",
  "mode DEMO": "Tryb zmieniony na rachunek demo",
  "mode DRY_RUN": "Tryb zmieniony na symulację",
  "experiments on": "Strategie na próbę włączone na rachunku demo",
  "experiments off": "Strategie na próbę wyłączone na rachunku demo",
  "demo-account": "Zlecenia dozwolone na tym jednym rachunku",
  "try-order": "Próba zlecenia",
  paper: "Pieniądze symulacji",
};

/** What happened. The journal names switches by their codes, everything else is already a sentence. */
export function alert({ kind, text, payload, time }: Schemas["Alert"]): string {
  const { key, value, reason } = payload as { key?: unknown; value?: unknown; reason?: unknown };
  const [code = ""] = String(key).split(":");
  const what = kind === "control" ? (SWITCHES[`${code} ${String(value)}`] ?? SWITCHES[code]) : undefined;
  if (!what) return commas(inWarsaw(text, time));
  return reason ? `${what}: ${commas(String(reason))}` : what;
}

export const ROLE: Record<string, { name: string; job: string }> = {
  researcher: {
    name: "Wiadomości",
    job: "czyta ogłoszenia banków centralnych i urzędów, może dodać przerwę w handlu",
  },
  auditor: { name: "Audyt", job: "po sesji czyta dziennik i mówi, co warto sprawdzić" },
  scientist: { name: "Pomysły", job: "raz w tygodniu proponuje, co jeszcze zbadać" },
};
