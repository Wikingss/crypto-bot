/** Is it working? One answer for the whole panel, from the worst thing that is known. */

import type { Body } from "./api";
import { ago, moment } from "./clock";

type Overview = Body<"/api/overview">;

export type Tone = "good" | "idle" | "warn" | "bad";

export interface Verdict {
  tone: Tone;
  title: string;
  /** Sentences, the most important first. Commands stand between backticks. */
  reasons: string[];
}

/** How the last questions about the overview went. */
export interface Line {
  /** Seconds since the last good answer; null when there was none yet. */
  age: number | null;
  failure: string | null;
}

/** Seconds without an answer after which the numbers count as old: three questions in a row were lost. */
export const LOST_AFTER = 15;

export function judge(overview: Overview | null, { age, failure }: Line): Verdict {
  if (!overview || age === null) {
    if (!failure) return { tone: "idle", title: "Łączę się z systemem", reasons: [] };
    return { tone: "bad", title: "Brak połączenia z systemem", reasons: [failure, WHERE_TO_LOOK] };
  }
  if (age > LOST_AFTER) {
    const old = `Ostatnia odpowiedź przyszła ${ago(age)}. Liczby na tej stronie są z tamtej chwili.`;
    if (!failure) return { tone: "idle", title: "Odświeżam dane", reasons: [old] };
    return { tone: "bad", title: "Brak połączenia z systemem", reasons: [old, failure, WHERE_TO_LOOK] };
  }
  const found = overview.origin.source === "replay" ? stopped(overview) : findings(overview);
  const worst = found.find((f) => f.tone === "bad") ?? found[0] ?? calm(overview);
  const others = found.filter((f) => f !== worst && (f.tone === "bad" || worst.tone !== "bad"));
  const named = others.flatMap((f) => [`${f.title}. ${f.reasons[0] ?? ""}`, ...f.reasons.slice(1)]);
  return { ...worst, reasons: [...worst.reasons, ...named] };
}

const WHERE_TO_LOOK =
  "Stąd nie widać, czy system handluje. Sprawdź internet w telefonie, a potem to, czy serwer jest włączony.";

/** May the numbers of the trader be shown as those of this moment? */
export function trusted(overview: Overview | null, age: number | null): boolean {
  if (!overview || age === null || age > LOST_AFTER) return false;
  // a replay shows the past, and its banner says so
  if (overview.origin.source === "replay") return true;
  const { account, gate, risk, terminal } = overview;
  return alive(overview, "trader") && ![account, gate, risk, terminal].some((view) => view?.stale);
}

const alive = (overview: Overview, name: string) => overview.processes.some((p) => p.name === name && p.alive);

/** What a person has to know, by importance. */
function findings(overview: Overview): Verdict[] {
  const { account, gate, risk, origin, processes } = overview;
  if (!alive(overview, "trader")) return [silence(overview), ...stopped(overview)];

  const found: Verdict[] = [];
  const problems = overview.problems.map(sentence);
  // each process has at most one sentence, so any further one is about the data of the trader
  const ill = processes.filter((p) => !p.alive || p.status === "error").length;
  if (account?.source === "mt5" && !account.is_demo)
    found.push({ tone: "bad", title: "To nie jest rachunek demo", reasons: problems });
  else if (problems.length > ill)
    found.push({ tone: "bad", title: "Brakuje świeżych danych", reasons: problems });
  found.push(...stopped(overview));
  if (risk?.halted)
    found.push({
      tone: "bad",
      title: "Handel zablokowany",
      reasons: [
        `Powód: ${risk.halted}.`,
        'Zdjąć blokadę można tylko na serwerze: `desk resume --reason "tu powód"`.',
      ],
    });
  if (ill > 0 && problems.length === ill)
    found.push({ tone: "warn", title: "Działa, ale nie wszystko", reasons: problems });
  if (gate && gate.mode !== origin.mode)
    found.push({
      tone: "warn",
      title: "Czeka na zmianę trybu",
      reasons: [
        `Tryb przełączono, ale program handlowy pracuje jeszcze w trybie ${gate.mode === "DEMO" ? "demo" : "symulacji"}.`,
      ],
    });
  if (gate && !gate.open)
    found.push({
      tone: "warn",
      title: "Nie otwiera nowych pozycji",
      reasons: gate.blocked_by.length > 0 ? gate.blocked_by.map(sentence) : ["Program nie podał powodu."],
    });
  return found;
}

/** Without the trader the server reports nothing but the processes, and here they fit into one sentence. */
function silence({ processes, origin }: Overview): Verdict {
  const quiet = processes.filter((p) => !p.alive);
  const last = quiet.find((p) => p.name === "trader")?.age_seconds ?? null;
  const others = quiet.filter((p) => p.name !== "trader").map((p) => p.label);
  const reasons = [
    last === null
      ? "Dopóki nie ruszy, nic nie handluje."
      : `Ostatnio odezwał się ${ago(last)}. ${
          origin.source === "mt5"
            ? "Otwartych pozycji pilnują teraz tylko stop lossy u brokera. Zamknąć je można też ręcznie w MetaTraderze 5."
            : "Teraz nic się nie otwiera ani nie zamyka."
        }`,
    quiet.some((p) => p.name === "supervisor")
      ? "Nikt go sam nie uruchomi: zajrzyj na serwer."
      : "Nadzorca sam uruchamia go ponownie. Jeśli to potrwa dłużej niż 10 minut, zajrzyj na serwer.",
  ];
  if (others.length > 0) reasons.push(`Nie działają też: ${others.join(", ")}.`);
  return {
    tone: "bad",
    title: last === null ? "Program handlowy jeszcze nie ruszył" : "Program handlowy milczy",
    reasons,
  };
}

function stopped({ kill, now }: Overview): Verdict[] {
  if (!kill.engaged) return [];
  const who = kill.actor && (kill.actor === "cli" ? "polecenie na serwerze" : kill.actor);
  const source = [kill.since && moment(kill.since, Date.parse(now)), who].filter(Boolean).join(", ");
  return [
    {
      tone: "bad",
      title: "Zatrzymane wyłącznikiem",
      reasons: [
        `Powód: ${kill.reason ?? "nie podano"}${source && ` (${source})`}.`,
        'Nowe pozycje się nie otworzą. Wznowić handel można tylko na serwerze: `desk unkill --reason "tu powód"`.',
      ],
    },
  ];
}

function calm({ origin, now, today }: Overview): Verdict {
  if (origin.source === "replay")
    return {
      tone: "idle",
      title: "Odtwarzanie historii",
      reasons: [
        "To zapis próby na dawnych notowaniach, a nie działający system. Ten ma osobny panel.",
        // whether it is still running is unknown: its signs of life are as old as the history it plays
        `Zapis sięga do ${moment(now, 0)}.`,
      ],
    };
  const over = today.flat_by !== null && Date.parse(now) >= Date.parse(today.flat_by);
  const reason = !today.market_open
    ? "Rynek jest zamknięty, system czeka na następną sesję."
    : over
      ? "Na dziś koniec. Nowe pozycje dopiero w następnej sesji."
      : "Rynek jest otwarty, system czeka na sygnały.";
  return { tone: "good", title: "Działa", reasons: [reason] };
}

/** Reasons come from the program as fragments, and abbreviations at their end bring a dot of their own. */
function sentence(text: string): string {
  const full = (text.charAt(0).toUpperCase() + text.slice(1)).trim().replace(/\.\.$/, ".");
  return /[.!?…]$/.test(full) ? full : `${full}.`;
}
