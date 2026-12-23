/** How the desk did: the account, every session, every month and every trade. */

import { useState } from "react";
import { type Body, type Schemas, useAnswer } from "../api";
import { DailyChart } from "../charts/daily";
import { EquityChart } from "../charts/equity";
import { weekly } from "../charts/scale";
import { day, hour, moment, month, sessionOf, span } from "../clock";
import {
  amount,
  count,
  inCurrency,
  inR,
  lots,
  number,
  plural,
  price,
  priceDigits,
  result,
  share,
  spread,
} from "../numbers";
import {
  Choice,
  type Column,
  Empty,
  Facts,
  Fold,
  Loaded,
  Money,
  Origin,
  Section,
  Table,
  usePages,
} from "../parts";
import * as words from "../words";

/** Sessions, and about as many days as they take. */
const PERIODS = [
  ["20", "20 sesji", 30],
  ["60", "60 sesji", 90],
  ["250", "rok", 365],
  ["500", "dwa lata", 730],
] as const;
type Period = (typeof PERIODS)[number][0];
/** Above this a bar for every session would be thinner than a hair on a phone. */
const MOST_BARS = 120;

type Filter = { mode: Schemas["Mode"] | null };

export function ResultsPage() {
  const { data } = useAnswer("/api/overview");
  const [period, setPeriod] = useState<Period>("60");
  const [chosen, setMode] = useState<Schemas["Mode"] | null>(null);
  const current = data?.origin.mode ?? "DRY_RUN";
  const mode = chosen ?? current;
  const days = PERIODS.find(([name]) => name === period)![2];
  // the running mode needs no parameter, so its answers are shared with the first page
  const filter: Filter = { mode: mode === current ? null : mode };
  return (
    <>
      <h1>Wyniki</h1>
      <div className="filters">
        <Choice
          name="Okres"
          value={period}
          options={PERIODS.map(([name, label]) => [name, label])}
          onChange={setPeriod}
        />
        {data?.origin.source !== "replay" && (
          <Choice
            name="Tryb"
            value={mode}
            options={[
              ["DRY_RUN", "symulacja"],
              ["DEMO", "rachunek demo"],
            ]}
            onChange={setMode}
          />
        )}
      </div>
      {mode !== current && <p className="warning">To nie jest tryb, który teraz pracuje.</p>}
      <Daily sessions={Number(period)} filter={filter} />
      <EquityOverTime days={days} filter={filter} />
      {mode === current && data && <Summary overview={data} />}
      <Costs filter={filter} />
      <Months filter={filter} />
      <Trades key={mode} filter={filter} />
    </>
  );
}

const IN_R = "Wynik w\u00a0R";
const NOTHING = "Pojawi się po pierwszej zamkniętej transakcji w tym trybie.";

function Daily({ sessions, filter }: { sessions: number; filter: Filter }) {
  const answer = useAnswer("/api/daily", { sessions, ...filter });
  // counted, not taken from the chosen period: a young desk has fewer sessions than it was asked for
  const weeks = (answer.data?.rows.length ?? 0) > MOST_BARS;
  return (
    <Section title={weeks ? "Wynik każdego tygodnia" : "Wynik każdej sesji"}>
      <Loaded answer={answer}>
        {({ rows, origin, now }) => {
          if (!rows.some((r) => r.trades > 0)) return <Empty>{NOTHING}</Empty>;
          return (
            <>
              <Origin of={origin} />
              <DailyChart
                bars={weeks ? weekly(rows) : rows.map((r) => ({ ...r, last: r.day }))}
                weeks={weeks}
                currency={origin.currency}
                now={Date.parse(now)}
              />
              <Fold title={weeks ? "Wszystkie sesje w tabeli" : "Te same liczby w tabeli"}>
                {() => (
                  <Table
                    name="Wynik każdej sesji"
                    rows={rows.toReversed()}
                    id={(r) => r.day}
                    columns={[
                      {
                        head: "Sesja",
                        cell: (r) => day(r.day, Date.parse(now)) + (r.finished ? "" : ", trwa"),
                      },
                      { head: "Transakcje", cell: (r) => count(r.trades), figure: true },
                      {
                        head: "Średnia z 20",
                        cell: (r) => result(r.mean_20, null),
                        figure: true,
                        wide: true,
                      },
                      {
                        head: "Średnia z 60",
                        cell: (r) => result(r.mean_60, null),
                        figure: true,
                        wide: true,
                      },
                      { head: IN_R, cell: (r) => <Money value={r.r} currency={null} />, figure: true },
                      {
                        head: inCurrency("Wynik", origin.currency),
                        cell: (r) => <Money value={r.net} currency={null} />,
                        figure: true,
                      },
                    ]}
                    details={(r) => {
                      const none = r.finished ? "za mało sesji" : "gdy sesja się skończy";
                      return (
                        <Facts
                          rows={[
                            [
                              "Średnia z 20 sesji do tego dnia",
                              r.mean_20 === null ? none : result(r.mean_20, origin.currency),
                            ],
                            [
                              "Średnia z 60 sesji do tego dnia",
                              r.mean_60 === null ? none : result(r.mean_60, origin.currency),
                            ],
                          ]}
                        />
                      );
                    }}
                  />
                )}
              </Fold>
            </>
          );
        }}
      </Loaded>
    </Section>
  );
}

function EquityOverTime({ days, filter }: { days: number; filter: Filter }) {
  const answer = useAnswer("/api/equity", { days, ...filter });
  return (
    <Section title="Kapitał">
      <Loaded answer={answer}>
        {(equity) => {
          const { points, origin, now } = equity;
          if (points.length < 2)
            return <Empty>Kapitał zapisuje się co minutę, od chwili gdy ruszy program handlowy.</Empty>;
          return (
            <>
              <EquityChart equity={equity} />
              <Fold title="Te same liczby w tabeli">
                {() => (
                  <Table
                    name="Kapitał w czasie"
                    rows={points.toReversed()}
                    id={(p) => p.time}
                    columns={[
                      { head: "Czas", cell: (p) => moment(p.time, Date.parse(now)) },
                      { head: "Najniżej", cell: (p) => amount(p.low, null), figure: true, wide: true },
                      { head: "Najwyżej", cell: (p) => amount(p.high, null), figure: true, wide: true },
                      {
                        head: inCurrency("Saldo", origin.currency),
                        cell: (p) => amount(p.balance, null),
                        figure: true,
                      },
                      {
                        head: inCurrency("Kapitał", origin.currency),
                        cell: (p) => amount(p.equity, null),
                        figure: true,
                      },
                    ]}
                    details={(p) => (
                      <Facts
                        rows={[
                          ["Najniżej od wcześniejszego odczytu", amount(p.low, origin.currency)],
                          ["Najwyżej od wcześniejszego odczytu", amount(p.high, origin.currency)],
                          ["Ryzyko otwartych pozycji", amount(p.open_risk, origin.currency)],
                        ]}
                      />
                    )}
                  />
                )}
              </Fold>
            </>
          );
        }}
      </Loaded>
    </Section>
  );
}

type Figures = Schemas["Figures"];

/** The names of the key figures and how each is written. */
export const FIGURES = (currency: string | null): [string, (f: Figures) => React.ReactNode][] => [
  ["Wynik", (f) => <Money value={f.net} currency={currency} />],
  ["Średnio na sesję", (f) => <Money value={f.daily_mean} currency={currency} />],
  ["Najlepsza sesja", (f) => result(f.best_day, currency)],
  ["Najgorsza sesja", (f) => result(f.worst_day, currency)],
  ["Największy spadek od szczytu", (f) => amount(f.max_drawdown, currency)],
  ["Sesje", (f) => count(f.sessions)],
  ["Transakcje", (f) => count(f.trades)],
  ["Zyskowne transakcje", (f) => share(f.win_rate)],
  ["Średnio na transakcję", (f) => result(f.expectancy, currency)],
  ["Średnio na transakcję w\u00a0R", (f) => inR(f.expectancy_r)],
  ["Zyski podzielone przez straty", (f) => number(f.profit_factor, 2)],
];

function Summary({ overview }: { overview: Body<"/api/overview"> }) {
  const { last_20, last_60, total, origin } = overview;
  if (total.sessions === 0)
    return (
      <Section title="Podsumowanie">
        <Empty>Pojawi się po zakończeniu pierwszej sesji.</Empty>
      </Section>
    );
  return (
    <Section title="Podsumowanie" aside={<span className="note">tylko zakończone sesje</span>}>
      <Table
        name="Podsumowanie"
        rows={FIGURES(null)}
        id={([name]) => name}
        columns={[
          { head: inCurrency("Kwoty", origin.currency), cell: ([name]) => name },
          { head: "20 sesji", cell: ([, show]) => show(last_20), figure: true },
          { head: "60 sesji", cell: ([, show]) => show(last_60), figure: true },
          { head: "Od początku", cell: ([, show]) => show(total), figure: true },
        ]}
      />
    </Section>
  );
}

const DEAR: Record<NonNullable<Schemas["Costs"]["dear"]>, string> = {
  all: "Razem to ponad półtora raza więcej niż w badaniu. Z takimi kosztami większość strategii tylko traci",
  spread:
    "Spread jest ponad półtora raza większy niż w badaniu, a na prawdziwym rachunku dojdzie do niego poślizg",
};

/** The one question about the broker that a month on a demo account can answer. */
function Costs({ filter }: { filter: Filter }) {
  const answer = useAnswer("/api/costs", filter);
  return (
    <Section title="Koszty" aside={<span className="note">średnio na transakcję, 20 sesji</span>}>
      <Loaded answer={answer}>
        {({ costs, origin }) => {
          if (!costs) {
            return <Empty>W ostatnich 20 sesjach nie ma transakcji, które da się porównać z badaniem.</Empty>;
          }
          const { trades, spread, rest, studied_spread, studied_rest, dear } = costs;
          return (
            <>
              {dear && <p className="warning">{DEAR[dear]}, więc poszukaj tańszego brokera.</p>}
              <p className="note">
                Policzone z {plural(trades, "transakcji", "transakcji", "transakcji")}. Konta demo zwykle nie
                mają poślizgu, a prawdziwe mają, dlatego porównuj przede wszystkim spread.
              </p>
              <Table
                name="Koszty"
                rows={[
                  { name: "Spread", paid: spread, studied: studied_spread },
                  { name: "Poślizg i prowizja", paid: rest, studied: studied_rest },
                  { name: "Razem", paid: spread + rest, studied: studied_spread + studied_rest },
                ]}
                id={(r) => r.name}
                columns={[
                  { head: inCurrency("Kwoty", origin.currency), cell: (r) => r.name },
                  { head: "Na rachunku", cell: (r) => number(r.paid, 3), figure: true },
                  { head: "W badaniu", cell: (r) => number(r.studied, 3), figure: true },
                ]}
              />
            </>
          );
        }}
      </Loaded>
    </Section>
  );
}

function Months({ filter }: { filter: Filter }) {
  const answer = useAnswer("/api/monthly", filter);
  return (
    <Section title="Miesiące">
      <Loaded answer={answer}>
        {({ rows, origin }) =>
          rows.length === 0 ? (
            <Empty>Pierwszy miesiąc pojawi się po pierwszym odczycie rachunku.</Empty>
          ) : (
            <Table
              name="Miesiące"
              rows={rows.toReversed()}
              id={(m) => m.month}
              columns={[
                { head: "Miesiąc", cell: (m) => month(m.month) },
                { head: "Sesje", cell: (m) => count(m.sessions), figure: true, wide: true },
                { head: "Transakcje", cell: (m) => count(m.trades), figure: true, wide: true },
                { head: "Zyskowne", cell: (m) => share(m.win_rate), figure: true, wide: true },
                {
                  head: "Największy spadek",
                  cell: (m) => amount(m.max_drawdown, null),
                  figure: true,
                  wide: true,
                },
                {
                  head: "Zmiana kapitału",
                  cell: (m) => share(m.growth, { signed: true, places: 2 }),
                  figure: true,
                },
                {
                  head: inCurrency("Wynik", origin.currency),
                  cell: (m) => <Money value={m.net} currency={null} />,
                  figure: true,
                },
              ]}
              details={(m) => (
                <Facts
                  rows={[
                    ["Kapitał na początku miesiąca", amount(m.start_equity, origin.currency)],
                    ...FIGURES(origin.currency).map(([name, show]) => [name, show(m)] as const),
                  ]}
                />
              )}
            />
          )
        }
      </Loaded>
    </Section>
  );
}

function Trades({ filter }: { filter: Filter }) {
  const { answer, rows, more } = usePages("/api/trades", filter, (t) => t.intent_id);
  return (
    <Section title="Zamknięte transakcje">
      <Loaded answer={answer}>
        {({ origin, now }) =>
          rows.length === 0 ? (
            <Empty>{NOTHING}</Empty>
          ) : (
            <>
              <Table
                name="Zamknięte transakcje, od najnowszej"
                rows={rows}
                id={(t) => t.intent_id}
                group={(t) => `Sesja ${day(sessionOf(t.closed), Date.parse(now))}`}
                columns={tradeColumns(origin.currency)}
                details={(t) => <TradeDetails trade={t} currency={origin.currency} now={Date.parse(now)} />}
              />
              {more}
            </>
          )
        }
      </Loaded>
    </Section>
  );
}

const tradeColumns = (currency: string | null): Column<Schemas["Trade"]>[] => [
  { head: "Czas", cell: (t) => hour(t.closed) },
  {
    head: "Rynek",
    cell: (t) => (
      <>
        <b>{words.market(t.market, t.symbol)}</b> {words.side(t.side)}
      </>
    ),
  },
  { head: "Strategia", cell: (t) => words.strategy(t.strategy_id), wide: true },
  {
    head: "Dlaczego zamknięta",
    cell: (t) => (t.exit_reason ? words.EXIT[t.exit_reason] : "nieznane"),
    wide: true,
  },
  { head: IN_R, cell: (t) => <Money value={t.r} currency={null} />, figure: true },
  { head: inCurrency("Wynik", currency), cell: (t) => <Money value={t.net} currency={null} />, figure: true },
];

type Closed = Pick<Schemas["Trade"], "side" | "sl" | "exit" | "exit_reason">;

/** How much worse than its stop loss a trade was closed, or null if something else has closed it. */
export function beyondStop({ side, sl, exit, exit_reason }: Closed): number | null {
  return exit_reason === "STOP" && sl !== null && exit !== null ? side * (sl - exit) : null;
}

interface TradeProps {
  trade: Schemas["Trade"];
  currency: string | null;
  now: number;
}

function TradeDetails({ trade: t, currency, now }: TradeProps) {
  const digits = priceDigits(t.entry ?? t.exit ?? 0);
  const held = t.opened === null ? null : (Date.parse(t.closed) - Date.parse(t.opened)) / 1000;
  const beyond = beyondStop(t);
  return (
    <Facts
      rows={[
        ["Strategia", `${words.strategy(t.strategy_id)} (${t.strategy_id})`],
        ["Dlaczego zamknięta", t.exit_reason ? words.EXIT[t.exit_reason] : "nieznane"],
        ["Otwarta", t.opened ? moment(t.opened, now, { seconds: true }) : "nieznane"],
        ["Zamknięta", moment(t.closed, now, { seconds: true })],
        ["Trwała", held === null ? "nieznane" : span(held)],
        ["Cena otwarcia", price(t.entry, digits)],
        ["Cena zamknięcia", price(t.exit, digits)],
        ["Stop loss", price(t.sl, digits)],
        ["Cel zysku", t.tp === null ? "strategia go nie używa" : price(t.tp, digits)],
        ["Poślizg na otwarciu", t.slippage === null ? "nieznany" : spread(t.slippage, t.entry)],
        beyond !== null && ["Poślizg na stop lossie", spread(beyond, t.entry)],
        ["Wielkość", `${lots(t.volume)} lota`],
        ["Ryzyko, czyli 1 R", amount(t.risk, currency)],
        ["Wynik przed kosztami", result(t.gross, currency)],
        ["Prowizja, swap i opłaty", result(t.costs, currency)],
        ["Nazwa u brokera", t.symbol],
        ["Numer w dzienniku", t.intent_id],
      ]}
    />
  );
}
