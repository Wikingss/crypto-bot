/** The frame of the panel: whose account it is, whether the desk works, and the way to every page. */

import { useEffect, useMemo, useSyncExternalStore } from "react";
import { type Body, useAnswer } from "./api";
import { date, span } from "./clock";
import { Guard } from "./guard";
import { KillSwitch } from "./kill";
import { AiPage } from "./pages/ai";
import { AlertsPage } from "./pages/alerts";
import { DecisionsPage } from "./pages/decisions";
import { MarketsPage } from "./pages/markets";
import { NowPage } from "./pages/now";
import { ResultsPage } from "./pages/results";
import { StrategiesPage } from "./pages/strategies";
import { Judged, Lost, Mark, Replayed, useAge } from "./parts";
import { useUpdates } from "./update";
import { LOST_AFTER, changing, judge } from "./verdict";
import * as words from "./words";

/** The server knows only the address of the panel itself, so the page stands after the hash. */
const PAGES = {
  "#/": ["Teraz", NowPage],
  "#/wyniki": ["Wyniki", ResultsPage],
  "#/decyzje": ["Decyzje", DecisionsPage],
  "#/rynki": ["Rynki", MarketsPage],
  "#/strategie": ["Strategie", StrategiesPage],
  "#/ai": ["AI", AiPage],
  "#/alerty": ["Alerty", AlertsPage],
} as const;
type Address = keyof typeof PAGES;

function subscribe(tell: () => void): () => void {
  addEventListener("hashchange", tell);
  return () => removeEventListener("hashchange", tell);
}

const useAddress = (): Address =>
  useSyncExternalStore(subscribe, () => (location.hash in PAGES ? (location.hash as Address) : "#/"));

export function App() {
  const address = useAddress();
  const answer = useAnswer("/api/overview");
  const age = useAge(answer);
  const verdict = judge(answer.data, { age, failure: answer.failure });
  const lost = age === null ? answer.failure !== null : age > LOST_AFTER;
  const replay = answer.data?.origin.source === "replay";
  useUpdates(answer.failure === null && !lost);
  const title = verdict.tone === "bad" ? `! ${verdict.title}` : "Desk";
  useEffect(() => {
    document.title = title;
  }, [title]);
  useEffect(() => {
    // in braces: some browsers return a promise here, and React would take it for a clean-up
    scrollTo(0, 0);
  }, [address]);

  const [, Page] = PAGES[address];
  // this component is drawn every second, the page only when it has a reason of its own
  const page = useMemo(() => <Page />, [Page]);
  return (
    <Lost value={lost}>
      <KillSwitch overview={answer.data} age={age}>
        <header className={`top ${verdict.tone}`}>
          <div className="banner">
            <Account overview={answer.data} />
            <a href="#/" className="pulse">
              <Mark tone={verdict.tone} />
              {verdict.tone === "good" && age !== null
                ? `dane sprzed ${span(oldest(answer.data) + age)}`
                : replay && verdict.tone === "idle"
                  ? `zapis do ${date(answer.data!.now, 0)}`
                  : verdict.title}
            </a>
          </div>
          <nav aria-label="Strony panelu">
            {Object.entries(PAGES).map(([target, [name]]) => (
              <a key={target} href={target} aria-current={target === address ? "page" : undefined}>
                {name}
              </a>
            ))}
          </nav>
        </header>
        <main className={lost ? "lost" : undefined}>
          <Judged value={verdict}>
            <Replayed value={replay}>
              <Guard key={address}>{page}</Guard>
            </Replayed>
          </Judged>
        </main>
        <Explained />
      </KillSwitch>
    </Lost>
  );
}

/** Age of the oldest view of the trader when the answer was given. */
function oldest(overview: Body<"/api/overview"> | null): number {
  const { account, gate, risk, terminal } = overview ?? {};
  return Math.max(0, ...[account, gate, risk, terminal].map((view) => view?.age_seconds ?? 0));
}

/** Neither name would be true while the desk goes over from one account to the other. */
const MOVING = {
  DEMO: { name: "Zmiana trybu", meaning: "z symulacji na rachunek demo" },
  DRY_RUN: { name: "Zmiana trybu", meaning: "z rachunku demo na symulację" },
};

function Account({ overview }: { overview: Body<"/api/overview"> | null }) {
  if (!overview) return <strong>Panel</strong>;
  const { account, origin } = overview;
  if (account?.source === "mt5" && !account.is_demo) return <strong>To NIE jest rachunek demo</strong>;
  const { name, meaning } = changing(overview) ? MOVING[origin.mode] : words.SOURCE[origin.source];
  return (
    <span className="account">
      <strong>{name}</strong>
      <span>
        {origin.source === "mt5" && account?.source === "mt5" ? `${account.server}, ${account.login}, ` : ""}
        {meaning}
      </span>
    </span>
  );
}

function Explained() {
  return (
    <footer>
      <p>
        <b>Co to jest R?</b> 1 R to kwota, którą system ryzykuje w jednej transakcji: tyle traci, gdy zadziała
        stop loss. Wynik +2 R to zysk dwa razy większy od tego ryzyka. Dzięki R da się porównać transakcje
        różnej wielkości.
      </p>
      <p>
        <b>Sesja</b> to dzień handlowy. Zaczyna się o 17:00 w Nowym Jorku, czyli zwykle o 23:00 w Polsce
        poprzedniego dnia. Godziny w panelu są polskie.
      </p>
    </footer>
  );
}
