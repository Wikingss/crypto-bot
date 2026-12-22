/** The published report of the strategy lab. */

import { useState } from "react";
import type { Schemas } from "../api";
import { CurveChart } from "../charts/curve";
import { date, moment, month } from "../clock";
import { amount, chance, commas, count, inR, number, plural, result, share } from "../numbers";
import { Choice, Facts, Fold, Mark, Money, Section, Table } from "../parts";
import * as words from "../words";

type Report = Schemas["LabReport"];
type Score = Schemas["Score"];

export function LabReport({ report, now }: { report: Report; now: number }) {
  return (
    <>
      <Section title="Czy to w ogóle może działać" aside={<span className="note">{date(report.created, now)}</span>}>
        <Proof report={report} now={now} />
      </Section>
      <Section title="Przebieg w badaniu">
        <Curves report={report} />
      </Section>
      <Section title="Co dałoby to na rachunku">
        <Accounts cases={report.accounts} />
      </Section>
      <Section title={`Zbadane pomysły: ${count(report.trials.length)}`}>
        <Trials report={report} />
      </Section>
    </>
  );
}

function Proof({ report, now }: { report: Report; now: number }) {
  return (
    <>
      <p className="lead">
        Zbadano {plural(report.trials_counted, "ustawienie", "ustawienia", "ustawień")} na danych od 2009 roku. Przy tylu próbach
        coś zawsze wypadnie dobrze przez przypadek, dlatego cały sposób wyboru musiał spełnić warunki ustalone wcześniej.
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
          { head: "Badanie", cell: (p) => <Money value={p.research.mean_r} currency={null} places={3} />, figure: true },
          { head: "Dane na koniec", cell: (p) => <Money value={p.holdout?.mean_r ?? null} currency={null} places={3} />, figure: true },
          { head: "Pewność zysku", cell: (p) => chance(p.probability), figure: true },
        ]}
        details={(p) => (
          <>
            <p>{p.description}.</p>
            <Facts rows={[["Średnio dziennie, z zapasem 95%", `od ${inR(p.low, 4)} do ${inR(p.high, 4)}`]]} />
            <Scores research={p.research} holdout={p.holdout} />
          </>
        )}
      />
      <p className="note">
        Średni wynik jednej transakcji po kosztach, w R. „Dane na koniec” to lata, których nie oglądano, dopóki wybór nie był
        zamknięty.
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
                ["Szansa, że najlepszy pomysł to samo szczęście", chance(report.spa)],
                ["Najlepszy z jednej połowy danych wypada słabo w drugiej", chance(report.pbo)],
                ["Najlepszy z jednej połowy danych traci w drugiej", chance(report.winner_loses)],
                ["Strategie wybrano na kwartał od", report.quarter ? date(`${report.quarter}T12:00:00Z`, now) : "nie podano"],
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
            <Facts rows={Object.entries(report.data).map(([name, print]) => [words.market(name), String(print)] as const)} />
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
        Suma wyników w R, miesiąc po miesiącu. Każdy wykres ma własną skalę. Zacieniony koniec to dane odłożone na koniec, a
        przerwa w linii to miesiące bez pełnych danych.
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

function Accounts({ cases }: { cases: Report["accounts"] }) {
  const percent = (value: number) => share(value, { signed: true });
  return (
    <>
      <p className="note">
        Zmiana salda w ciągu miesiąca, gdyby te same transakcje zawierał rachunek danej wielkości. Małego nie stać na większość
        sygnałów, bo najmniejsza pozycja ryzykuje za dużo. „Złoto od 1 oz” to najmniejsza pozycja u brokera.
      </p>
      <Table
        name="Wynik miesiąca według wielkości rachunku"
        rows={cases}
        id={(c) => `${c.balance} ${c.contract} ${c.risk_per_trade}`}
        columns={[
          {
            head: "Saldo",
            cell: (c) => (
              <>
                <b>{amount(c.balance, null, 0)}</b>{" "}
                <span className="note below">
                  {`ryzyko\u00a0${share(c.risk_per_trade, { places: 2 })}, złoto\u00a0od\u00a0${commas(c.contract).replace(" ", "\u00a0")}`}
                </span>
              </>
            ),
          },
          { head: "Słaby miesiąc", cell: (c) => percent(c.month_p05), figure: true },
          { head: "Typowy miesiąc", cell: (c) => percent(c.month_median), figure: true },
          { head: "Dobry miesiąc", cell: (c) => percent(c.month_p95), figure: true },
        ]}
        details={(c) => (
          <Facts
            rows={[
              ["Słaby miesiąc, gorszy jest co dwudziesty", percent(c.month_p05)],
              ["Dobry miesiąc, lepszy jest co dwudziesty", percent(c.month_p95)],
              ["Miesiące ze stratą", share(c.losing_months, { places: 0 })],
              ["Sygnały, na które stać rachunek", share(c.traded, { places: 0 })],
              ["Największy spadek w ciągu miesiąca", share(c.max_drawdown)],
              ["Ryzyko jednej transakcji", share(c.risk_per_trade, { places: 2 })],
              ["Najmniejsza pozycja w złocie", commas(c.contract)],
              ["Policzone miesiące", `${count(c.months)}, ${c.period}`],
            ]}
          />
        )}
      />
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
            ["kept", `dopuszczone (${kept.length})`],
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
            { head: "Badanie w\u00a0R", cell: (t) => <Money value={t.research.mean_r} currency={null} places={3} />, figure: true },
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
          { head: "Badanie w\u00a0R", cell: (c) => <Money value={c.research.mean_r} currency={null} places={3} />, figure: true },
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
  ["Średnio na transakcję", (s) => inR(s.mean_r, 3)],
  ["Koszt transakcji", (s) => inR(s.cost_r, 3).replace("+", "")],
  ["Zyskowne transakcje", (s) => share(s.win_rate)],
  ["Zyski przez straty", (s) => number(s.profit_factor, 2)],
  ["Współczynnik Sharpe’a", (s) => number(s.sharpe, 2)],
  ["Siła dowodu (t)", (s) => number(s.t, 1)],
  ["Największy spadek", (s) => inR(s.max_drawdown_r, 0).replace("+", "")],
  ["Lata na plusie", (s) => share(s.positive_years, { places: 0 })],
];

function Scores({ research, holdout }: { research: Score; holdout: Score | null }) {
  const years = (s: Score) => `${month(s.start.slice(0, 7), { short: true })} – ${month(s.end.slice(0, 7), { short: true })}`;
  return (
    <Table
      name="Szczegóły wyniku"
      rows={SCORE}
      id={([name]) => name}
      columns={[
        { head: "", cell: ([name]) => name },
        { head: `Badanie, ${years(research)}`, cell: ([, show]) => show(research), figure: true },
        {
          head: holdout ? `Dane na koniec, ${years(holdout)}` : "Dane na koniec",
          cell: ([, show]) => (holdout ? show(holdout) : "zamknięte"),
          figure: true,
        },
      ]}
    />
  );
}
