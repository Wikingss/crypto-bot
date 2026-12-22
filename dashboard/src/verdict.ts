/** Is it working? One answer for the whole panel, from the worst thing that is known. */

import type { Body } from "./api";
import { ago, moment, span } from "./clock";

type Overview = Body<"/api/overview">;
type Process = Overview["processes"][number];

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
  const found = overview.origin.source === "replay" ? stopped(overview) : findings(overview);
  const alarm = found.find((f) => f.tone === "bad");
  if (age > LOST_AFTER) {
    const old = [`Ostatnia odpowiedź przyszła ${ago(age)}. Liczby na tej stronie są z tamtej chwili.`];
    if (alarm)
      old.push(`Stan z tamtej chwili: ${alarm.title.charAt(0).toLowerCase()}${alarm.title.slice(1)}.`);
    if (!failure) return { tone: "idle", title: "Odświeżam dane", reasons: old };
    return {
      tone: "bad",
      title: "Brak połączenia z systemem",
      reasons: [...old, failure, WHERE_TO_LOOK],
    };
  }
  const worst = alarm ?? found[0] ?? calm(overview);
  const others = found.filter((f) => f !== worst && (f.tone === "bad" || worst.tone !== "bad"));
  const named = others.flatMap((f) => [`${f.title}. ${f.reasons[0] ?? ""}`, ...f.reasons.slice(1)]);
  return { ...worst, reasons: [...worst.reasons, ...named] };
}

const WHERE_TO_LOOK =
  "Stąd nie widać, czy system handluje. Sprawdź internet w telefonie, a potem to, czy serwer jest włączony.";

export type Views = readonly ({ stale: boolean } | null)[];

/** May the numbers of the trader, or only those of some of its views, be shown as those of this moment? */
export function trusted(overview: Overview | null, age: number | null, views?: Views): boolean {
  if (!overview || age === null || age > LOST_AFTER) return false;
  // a replay shows the past, and its banner says so
  if (overview.origin.source === "replay") return true;
  const { account, gate, risk, terminal } = overview;
  return !!worker(overview) && !(views ?? [account, gate, risk, terminal]).some((view) => view?.stale);
}

/**
 * The mode was changed, and the trader still reports the account of the one before. It does so until nothing
 * is open there, and its numbers belong to neither name.
 */
export const changing = ({ account, origin }: Overview) =>
  account !== null && account.source !== origin.source;

/** The trader, if it gives signs of life. */
const worker = ({ processes }: Overview) => processes.find((p) => p.name === "trader" && p.alive);

/** The desk trades without the agents, and the supervisor only repeats the silence of others. */
const PARTLY: readonly Process["name"][] = ["trader", "collector"];

/** What a person has to know, by importance. */
function findings(overview: Overview): Verdict[] {
  const { account, gate, risk, terminal, origin, processes } = overview;
  const trader = worker(overview);
  if (!trader) return [silence(overview), ...stopped(overview)];

  const found: Verdict[] = [];
  const problems = overview.problems.map(sentence);
  // the processes come first, each with at most one sentence; any further one is about the data of the trader
  const ill = problems.slice(0, processes.filter((p) => !p.alive || p.status === "error").length);
  const behind = problems.length > ill.length;
  const cut = terminal?.connected === false;
  if (account?.source === "mt5" && !account.is_demo)
    found.push({ tone: "bad", title: "To nie jest rachunek demo", reasons: problems });
  else if (cut) found.push(cutOff(overview, behind));
  else if (behind && trader.status === "busy") found.push(occupied(overview, trader));
  else if (behind) found.push({ tone: "bad", title: "Brakuje świeżych danych", reasons: problems });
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
  if (!cut)
    for (const p of processes)
      if (p.alive && p.status === "degraded" && PARTLY.includes(p.name))
        ill.push(sentence(`Proces „${p.label}” działa częściowo: ${p.detail}`));
  if (ill.length > 0) found.push({ tone: "warn", title: "Działa, ale nie wszystko", reasons: ill });
  if (gate && gate.mode !== origin.mode)
    found.push({
      tone: "warn",
      title: "Czeka na zmianę trybu",
      reasons: [
        `Najpierw zamknie to, co jest jeszcze otwarte w trybie ${gate.mode === "DEMO" ? "demo" : "symulacji"}. Do tego czasu nie otworzy nic nowego.`,
      ],
    });
  if (gate && !gate.open && !cut) {
    const reasons =
      gate.blocked_by.length > 0 ? gate.blocked_by.map(sentence) : ["Program nie podał powodu."];
    if (lostDay(overview)) reasons.push("Na dziś koniec, w następnej sesji program sam zacznie znowu.");
    found.push({ tone: "warn", title: "Nie otwiera nowych pozycji", reasons });
  }
  return found;
}

/** The loss of the day is the only thing that keeps the gate shut; whatever else does may outlast the day. */
const lostDay = ({ gate, risk }: Overview) => gate?.blocked_by.length === 1 && !!risk?.over;

const TRADER = "Program handlowy";
const BY_PHONE = "zamknąć je można w aplikacji MetaTrader 5, także na telefonie";

/** Who looks after the open positions while the trader cannot. */
function unattended({ account, origin, risk }: Overview): string {
  if (risk?.positions === 0) return "Przy ostatnim odczycie nic nie było otwarte.";
  if ((account ?? origin).source !== "mt5") return "Teraz nic się nie otwiera ani nie zamyka.";
  return `Otwartych pozycji pilnują teraz tylko stop lossy u brokera, a ${BY_PHONE}.`;
}

/** What becomes of the open positions when the kill switch is used at this moment. */
export function closing(overview: Overview | null, age: number | null): string {
  if (!overview || age === null || age > LOST_AFTER)
    return "Otwarte pozycje zamknie program handlowy, jeśli działa. Stąd teraz tego nie widać.";
  const trader = worker(overview);
  if (trader && overview.terminal?.connected) return "Otwarte pozycje od razu zamknie program handlowy.";
  const why = trader ? "nie ma łączności z brokerem" : "nie działa";
  const until =
    (overview.account ?? overview.origin).source === "mt5"
      ? `Do tego czasu pilnują ich stop lossy u brokera, a ${BY_PHONE}.`
      : "";
  return `Otwartych pozycji program handlowy teraz nie zamknie, bo ${why}. Zrobi to, gdy tylko będzie mógł. ${until}`.trim();
}

const AT_THE_TERMINAL =
  "sprawdź na serwerze, czy MetaTrader jest zalogowany i czy nie czeka w nim jakieś okno";

/** The trader works, but its terminal has no broker. The program's own words tell which kind of trouble it is. */
function cutOff(overview: Overview, lasts: boolean): Verdict {
  const { account, gate, risk, today } = overview;
  const reasons = (gate?.blocked_by ?? []).map(sentence);
  if (risk) reasons.push(unattended(overview));
  if (account?.stale) reasons.push(from(account));
  // brokers rest when the market does, and then nobody has to get up
  const matters = today.market_open || (risk?.positions ?? 0) > 0;
  if (!matters)
    reasons.push(
      "Rynek jest teraz zamknięty, więc to jeszcze nie szkodzi.",
      `Jeśli nie minie do otwarcia, ${AT_THE_TERMINAL}.`,
    );
  else if (account && account.age_seconds > 900) reasons.push(`Samo nie wróciło: ${AT_THE_TERMINAL}.`);
  else
    reasons.push(
      "Program sam łączy się ponownie.",
      `Jeśli to potrwa dłużej niż 15 minut, ${AT_THE_TERMINAL}.`,
    );
  return { tone: lasts && matters ? "bad" : "warn", title: "Brak łączności z brokerem", reasons };
}

const from = ({ age_seconds }: { age_seconds: number }) =>
  `Liczby na tej stronie są sprzed ${span(age_seconds)}.`;

/** A trader that waits for an answer posts nothing. It says so first, and after five minutes it counts as silent. */
function occupied({ account }: Overview, { detail }: Process): Verdict {
  return {
    tone: "warn",
    title: `${TRADER} ${account ? "jest zajęty" : "startuje"}`,
    reasons: [
      ...(detail ? [sentence(detail)] : []),
      account ? from(account) : "Pierwsze liczby pojawią się, gdy odczyta rachunek.",
    ],
  };
}

/** Without the trader the server reports nothing but the processes, and here they fit into one sentence. */
function silence(overview: Overview): Verdict {
  const quiet = overview.processes.filter((p) => !p.alive);
  const last = quiet.find((p) => p.name === "trader")?.age_seconds ?? null;
  const others = quiet.filter((p) => p.name !== "trader").map((p) => p.label);
  const reasons = [
    ...(last === null
      ? ["Dopóki nie ruszy, nic nie handluje."]
      : [`Ostatnio odezwał się ${ago(last)}.`, unattended(overview)]),
    quiet.some((p) => p.name === "supervisor")
      ? "Nikt go sam nie uruchomi: zajrzyj na serwer."
      : last !== null && last > 600
        ? "Nadzorca nie zdołał go uruchomić ponownie. Zajrzyj na serwer."
        : "Nadzorca sam uruchamia go ponownie. Jeśli to potrwa dłużej niż 10 minut, zajrzyj na serwer.",
  ];
  if (others.length > 0) reasons.push(`Nie działają też: ${others.join(", ")}.`);
  return {
    tone: "bad",
    title: `${TRADER} ${last === null ? "jeszcze nie ruszył" : "milczy"}`,
    reasons,
  };
}

function stopped({ kill, now, risk }: Overview): Verdict[] {
  if (!kill.engaged) return [];
  // open positions, and orders whose fate is not known yet
  const left = risk && !risk.stale ? risk.positions : null;
  const who = kill.actor && (kill.actor === "cli" ? "polecenie na serwerze" : kill.actor);
  const source = [kill.since && moment(kill.since, Date.parse(now)), who].filter(Boolean).join(", ");
  return [
    {
      tone: "bad",
      title: "Zatrzymane wyłącznikiem",
      reasons: [
        `Powód: ${kill.reason ?? "nie podano"}${source && ` (${source})`}.`,
        ...(left === null
          ? []
          : left > 0
            ? [`Jeszcze do zamknięcia: ${left}.`]
            : ["Nic nie jest już otwarte."]),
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
    ? "Rynek jest zamknięty, system czeka na otwarcie."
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
