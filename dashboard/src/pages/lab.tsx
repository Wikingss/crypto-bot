/** The published report of the strategy lab. */

import { useState } from "react";
import type { Schemas } from "../api";
import { CurveChart } from "../charts/curve";
import { date, moment, month } from "../clock";
import { UNKNOWN, amount, chance, commas, count, inCurrency, inR, number, result, share } from "../numbers";
import { Choice, Empty, Facts, Fold, Mark, Money, Section, Table } from "../parts";
import * as words from "../words";

type Report = Schemas["LabReport"];
type Score = Schemas["Score"];

export function LabReport({ report, now }: { report: Report; now: number }) {
  return (
    <>
      <Section
        title="Czy to w ogóle może działać"
        aside={<span className="note">{date(report.created, now)}</span>}
      >
        <Proof report={report} now={now} />
      </Section>
      <Section title="Przebieg w badaniu">
        <Curves report={report} />
      </Section>
      <Section title="Co dałoby to na rachunku">
        {report.running.length === 0 ? (
          <Empty>Raport nie podaje tego dla strategii, które mogą teraz handlować.</Empty>
        ) : (
          <>
            <p className="note">
              Średni miesiąc strategii, które mogą teraz handlować, i przedział, w którym mieści się 9 na 10
              miesięcy, gdyby rynek zachowywał się tak jak w podanych latach. Koszty transakcji są odjęte,
              koszt serwera nie. Strategie wybrano, znając już te lata, więc na żywo będzie raczej gorzej.
            </p>
            <Accounts cases={report.running} />
            <p className="note">
              Małego rachunku nie stać na wiele sygnałów, bo najmniejsza pozycja ryzykuje za dużo. „Złoto od 1
              oz” to najmniejsza pozycja u brokera, a dla indeksów przyjęto tu 0,10 USD za punkt. U brokera,
              który wymaga więcej, transakcji będzie mniej, a na małym rachunku może nie być żadnej.
            </p>
          </>
        )}
        <Fold title="To samo dla samej reguły wyboru">
          {() => (
            <>
              <p className="note">
                Reguła co kwartał brała inne strategie, więc to nie są wyniki tych, które mogą handlować
                teraz.
              </p>
              <Accounts cases={report.accounts} />
            </>
          )}
        </Fold>
      </Section>
      <Section title={`Zbadane pomysły: ${count(report.trials.length)}`}>
        <Trials report={report} />
      </Section>
    </>
  );
}

type Period = Pick<Score, "start" | "end">;
type Judged = Pick<Schemas["Trial"], "verdict"> & { research: Period; holdout: Period | null };

/** What the study found out. The gates judge only the rule that chooses, so their ticks prove no single idea. */
export function findings(trials: readonly Judged[]): { proven: string; period: string } {
  const passed = trials.filter((t) => t.verdict === "APPROVED").length;
  const years = trials
    .flatMap((t) => [t.research.start, (t.holdout ?? t.research).end])
    .map((day) => Number(day.slice(0, 4)));
  return {
    proven:
      passed === 0
        ? `Żaden z ${count(trials.length)} zbadanych pomysłów nie przeszedł wszystkich testów.`
        : `Pomysły, które przeszły wszystkie testy: ${count(passed)} z ${count(trials.length)}.`,
    period: `od ${Math.min(...years)} do ${Math.max(...years)}`,
  };
}

function Proof({ report, now }: { report: Report; now: number }) {
  const { proven, period } = findings(report.trials);
  return (
    <>
      <p className="lead">
        <b>{proven}</b> Badanie objęło lata {period}. Przy tylu próbach coś zawsze wypadnie dobrze przez
        przypadek, dlatego osobno oceniono sam sposób wybierania.{" "}
        {report.gates.every((g) => g.ok)
          ? "Spełnił wszystkie warunki, ustalone"
          : "Nie spełnił wszystkich warunków, ustalonych"}{" "}
        przed policzeniem wyników:
      </p>
      <ul className="checks">
        {report.gates.map((g) => (
          <li key={g.name}>
            <Mark tone={g.ok ? "good" : "bad"} /> {commas(g.detail)}
          </li>
        ))}
      </ul>
      <Table
        name="Wynik reguł wyboru"
        rows={report.portfolios}
        id={(p) => p.name}
        columns={[
          { head: "Reguła", cell: (p) => <b>{p.name}</b> },
          {
            head: "Badanie",
            cell: (p) => <Money value={p.research.mean_r} currency={null} places={3} />,
            figure: true,
          },
          { head: "Pewność zysku", cell: (p) => chance(p.probability), figure: true },
          {
            head: "Dane na koniec",
            cell: (p) => <Money value={p.holdout?.mean_r ?? null} currency={null} places={3} />,
            figure: true,
          },
        ]}
        details={(p) => (
          <>
            <p>{p.description}.</p>
            <Facts
              rows={[["Średnio dziennie, przedział ufności 95%", `od ${inR(p.low, 4)} do ${inR(p.high, 4)}`]]}
            />
            <Scores research={p.research} holdout={p.holdout} />
          </>
        )}
      />
      <p className="note">
        Średni wynik jednej transakcji po kosztach, w R. „Pewność zysku” liczono tylko z lat badania. „Dane na
        koniec” to lata późniejsze, których nie oglądano, dopóki wybór nie był zamknięty.
      </p>
      <Fold title="Zastrzeżenia i szczegóły badania">
        {() => (
          <>
            <ul className="notes">
              {report.notes.map((note) => (
                <li key={note}>{note}</li>
              ))}
            </ul>
            <Facts
              rows={[
                ["Próby wliczone w poprawkę na szczęście", count(report.trials_counted)],
                ["Szansa, że najlepszy pomysł to samo szczęście", chance(report.spa)],
                ["Najlepszy z jednej połowy danych wypada słabo w drugiej", chance(report.pbo)],
                ["Najlepszy z jednej połowy danych traci w drugiej", chance(report.winner_loses)],
                [
                  "Strategie wybrano na kwartał od",
                  report.quarter ? date(`${report.quarter}T12:00:00Z`, now) : "nie podano",
                ],
                ["Odcisk zbadanego kodu", report.code],
              ]}
            />
            <h3>Zaglądanie do danych odłożonych na koniec</h3>
            <p className="note">Każde spojrzenie osłabia ich dowód.</p>
            <ul className="log">
              {report.openings.map((o) => (
                <li key={o.ts}>
                  <time className="note">{moment(o.ts, now)}</time>
                  <span>
                    {o.reason}
                    <span className="note">kod {o.code}</span>
                  </span>
                </li>
              ))}
            </ul>
            <h3>Odciski danych</h3>
            <Facts
              rows={Object.entries(report.data).map(
                ([name, print]) => [words.market(name), String(print)] as const,
              )}
            />
          </>
        )}
      </Fold>
    </>
  );
}

function Curves({ report }: { report: Report }) {
  return (
    <>
      <p className="note">
        Suma wyników w R, miesiąc po miesiącu. Każdy wykres ma własną skalę. Zacieniony koniec to dane
        odłożone na koniec, a przerwa w linii to miesiące bez pełnych danych.
      </p>
      <div className="curves">
        {report.curves.map((curve) => (
          <CurveChart key={curve.name} name={words.strategy(curve.name)} curve={curve} />
        ))}
      </div>
      <Fold title="Te same liczby w tabeli">
        {() => {
          const months = [...new Set(report.curves.flatMap((c) => c.months))].sort().reverse();
          return (
            <Table
              name="Suma wyników w R na koniec miesiąca"
              rows={months}
              id={(m) => m}
              columns={[
                { head: "Miesiąc", cell: (m) => month(m, { short: true }) },
                ...report.curves.map((c) => ({
                  head: words.strategy(c.name),
                  cell: (m: string) => result(c.total_r[c.months.indexOf(m)], null, 1),
                  figure: true,
                })),
              ]}
            />
          );
        }}
      </Fold>
    </>
  );
}

type Case = Report["accounts"][number];
type Account<C> = {
  id: string;
  /** Any of its cases: they all have the same balance, risk and smallest position. */
  of: C;
  /** One for each period, in the order of the periods. */
  cases: (C | undefined)[];
};

/** The cases of the same account belong side by side: one period alone would promise too much, or too little. */
export function byAccount<C extends Pick<Case, "balance" | "contract" | "risk_per_trade" | "period">>(
  cases: readonly C[],
): { periods: string[]; accounts: Account<C>[] } {
  const periods = [...new Set(cases.map((c) => c.period))];
  const accounts = new Map<string, Account<C>>();
  for (const c of cases) {
    const id = `${c.balance} ${c.contract} ${c.risk_per_trade}`;
    const account = accounts.get(id) ?? { id, of: c, cases: periods.map(() => undefined) };
    account.cases[periods.indexOf(c.period)] = c;
    accounts.set(id, account);
  }
  return { periods, accounts: [...accounts.values()] };
}

/** From "2010-01 do 2023-12" to "2010–2023", with a sign that keeps the line from breaking at the dash. */
export const years = (period: string) => period.replace(/^(\d{4})-\d\d do (\d{4})-\d\d$/, "$1–\u2060$2");

const percent = (value: number | null) => share(value, { signed: true });

/** Shares of the balance with which every month begins. */
const MONTH: [string, (c: Case) => string][] = [
  ["Średni miesiąc", (c) => percent(c.month_mean)],
  ["Typowy miesiąc: połowa jest lepsza, połowa gorsza", (c) => percent(c.month_median)],
  ["Słaby miesiąc, gorszy jest co dwudziesty", (c) => percent(c.month_p05)],
  ["Dobry miesiąc, lepszy jest co dwudziesty", (c) => percent(c.month_p95)],
  ["Miesiące ze stratą", (c) => share(c.losing_months, { places: 0 })],
  ["Największy spadek w ciągu miesiąca", (c) => share(c.max_drawdown)],
  ["Sygnały, na które stać rachunek", (c) => share(c.traded, { places: 0 })],
  ["Policzone miesiące", (c) => count(c.months)],
];

function Accounts({ cases }: { cases: readonly Case[] }) {
  const { periods, accounts } = byAccount(cases);
  return (
    <Table
      name="Wynik miesiąca według wielkości rachunku"
      rows={accounts}
      id={(a) => a.id}
      columns={[
        {
          // the study reckons with an account in dollars, whatever the real one has
          head: inCurrency("Kwoty", "USD"),
          cell: ({ of }) => (
            <>
              <b>Saldo {amount(of.balance, null, 0)}</b>{" "}
              <span className="note below">
                ryzyko {share(of.risk_per_trade, { places: 2 })}, złoto od{" "}
                {commas(of.contract).replace(" ", "\u00a0")}
              </span>
            </>
          ),
        },
        ...periods.map((period, i) => ({
          head: `Jak w ${years(period)}`,
          cell: (a: Account<Case>) => <Month of={a.cases[i]} />,
          figure: true,
        })),
      ]}
      details={(a) => (
        <Table
          name="Miesiące w procentach salda"
          rows={MONTH}
          id={([name]) => name}
          columns={[
            { head: "Część salda", cell: ([name]) => name },
            ...periods.map((period, i) => ({
              head: years(period),
              cell: ([, show]: (typeof MONTH)[number]) => (a.cases[i] ? show(a.cases[i]) : UNKNOWN),
              figure: true,
            })),
          ]}
        />
      )}
    />
  );
}

function Month({ of }: { of: Case | undefined }) {
  if (!of) return UNKNOWN;
  const dollars = (part: number | null) => (part === null ? null : part * of.balance);
  return (
    <>
      <Money value={dollars(of.month_mean)} currency={null} places={0} />{" "}
      <span className="note below">
        od{"\u00a0"}
        {result(dollars(of.month_p05), null, 0)} do{"\u00a0"}
        {result(dollars(of.month_p95), null, 0)}
      </span>
    </>
  );
}

function Trials({ report }: { report: Report }) {
  const [which, setWhich] = useState<"kept" | "all" | "side">("kept");
  const kept = report.trials.filter((t) => t.verdict !== "REJECTED");
  const rows = which === "all" ? report.trials : kept;
  return (
    <>
      <div className="filters">
        <Choice
          name="Które pomysły"
          value={which}
          options={[
            // also those on trial, which have not passed the tests
            ["kept", `nieodrzucone (${kept.length})`],
            ["all", `wszystkie (${report.trials.length})`],
            ["side", `srebro (${report.checks.length})`],
          ]}
          onChange={setWhich}
        />
      </div>
      {which === "side" ? (
        <Side checks={report.checks} />
      ) : (
        <Table
          name="Zbadane pomysły"
          rows={rows}
          id={(t) => t.id}
          columns={[
            {
              head: "Pomysł",
              cell: (t) => (
                <>
                  <b>{words.FAMILY[t.family]?.name ?? t.family}</b>{" "}
                  <span className="note below">
                    {words.group(t.group)}, {words.VERDICT[t.verdict]}
                  </span>
                </>
              ),
            },
            { head: "Ustawienia", cell: (t) => words.settings(t.params), wide: true },
            {
              head: "Badanie w\u00a0R",
              cell: (t) => <Money value={t.research.mean_r} currency={null} places={3} />,
              figure: true,
            },
            {
              head: "Dane na koniec w\u00a0R",
              cell: (t) => <Money value={t.holdout?.mean_r ?? null} currency={null} places={3} />,
              figure: true,
            },
          ]}
          details={(t) => (
            <>
              <p>{words.FAMILY[t.family]?.idea}</p>
              <Facts
                rows={[
                  ["Werdykt", words.VERDICT[t.verdict]],
                  ["Dlaczego", t.reasons.join("; ") || "nie podano"],
                  ["Ustawienia", words.settings(t.params)],
                  ["Rynki", t.symbols.map((s) => words.market(s)).join(", ")],
                  ["Szansa na prawdziwą przewagę", chance(t.deflated)],
                  ["Szansa na tak dobry wynik bez przewagi", chance(t.adjusted_p)],
                  ["Średnio przy kosztach o połowę wyższych", inR(t.stressed_mean_r, 3)],
                  ["Nazwa w programie", t.id],
                ]}
              />
              <Scores research={t.research} holdout={t.holdout} />
            </>
          )}
        />
      )}
    </>
  );
}

function Side({ checks }: { checks: Report["checks"] }) {
  return (
    <>
      <p className="note">Srebro odłożono na bok i sprawdzono tylko do wglądu. Nic z tego nie wybrano.</p>
      <Table
        name="Te same pomysły na srebrze"
        rows={checks}
        id={(c) => c.id}
        columns={[
          { head: "Pomysł", cell: (c) => <b>{words.FAMILY[c.family]?.name ?? c.family}</b> },
          { head: "Ustawienia", cell: (c) => words.settings(c.params), wide: true },
          {
            head: "Badanie w\u00a0R",
            cell: (c) => <Money value={c.research.mean_r} currency={null} places={3} />,
            figure: true,
          },
          {
            head: "Dane na koniec w\u00a0R",
            cell: (c) => <Money value={c.holdout?.mean_r ?? null} currency={null} places={3} />,
            figure: true,
          },
        ]}
        details={(c) => (
          <>
            <p>{words.settings(c.params)}.</p>
            <Scores research={c.research} holdout={c.holdout} />
          </>
        )}
      />
    </>
  );
}

const SCORE: [string, (s: Score) => string][] = [
  ["Transakcje", (s) => count(s.trades)],
  ["W tym kupna", (s) => count(s.buys)],
  ["Średnio na transakcję", (s) => inR(s.mean_r, 3)],
  // a gain that comes from buying alone may be nothing but a market that has gone up
  ["Średnio na kupno", (s) => inR(s.buy_r, 3)],
  ["Średnio na sprzedaż", (s) => inR(s.sell_r, 3)],
  ["Koszt transakcji", (s) => inR(s.cost_r, 3).replace("+", "")],
  ["Zyskowne transakcje", (s) => share(s.win_rate)],
  ["Zyski przez straty", (s) => number(s.profit_factor, 2)],
  ["Współczynnik Sharpe’a", (s) => number(s.sharpe, 2)],
  ["Siła dowodu (t)", (s) => number(s.t, 1)],
  ["Największy spadek", (s) => inR(s.max_drawdown_r, 0).replace("+", "")],
  ["Lata na plusie", (s) => share(s.positive_years, { places: 0 })],
];

function Scores({ research, holdout }: { research: Score; holdout: Score | null }) {
  const months = (s: Score) =>
    `${month(s.start.slice(0, 7), { short: true })} – ${month(s.end.slice(0, 7), { short: true })}`;
  return (
    <Table
      name="Szczegóły wyniku"
      rows={SCORE}
      id={([name]) => name}
      columns={[
        { head: "", cell: ([name]) => name },
        { head: `Badanie, ${months(research)}`, cell: ([, show]) => show(research), figure: true },
        {
          head: holdout ? `Dane na koniec, ${months(holdout)}` : "Dane na koniec",
          cell: ([, show]) => (holdout ? show(holdout) : "zamknięte"),
          figure: true,
        },
      ]}
    />
  );
}
