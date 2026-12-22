/** What can be traded, at what cost, and when the desk stays out because of the news. */

import { use } from "react";
import { type Body, type Schemas, useAnswer } from "../api";
import { ago, inHours, moment, period, until } from "../clock";
import { amount, commas, count, number, price, priceDigits, share, spread } from "../numbers";
import { Age, Empty, Facts, Fold, LEFT_OUT, Loaded, Mark, Replayed, Section, Table, Tag } from "../parts";
import * as words from "../words";

export function MarketsPage() {
  return (
    <>
      <h1>Rynki</h1>
      <Quotes />
      <Scan />
      <Calendar />
    </>
  );
}

const name = (row: { market: string; symbol: string }) => <b>{words.market(row.market, row.symbol)}</b>;

function Quotes() {
  const answer = useAnswer("/api/markets");
  const quotes = answer.data?.quotes;
  const today = useAnswer("/api/overview").data?.today;
  const closed = !use(Replayed) && today?.market_open === false;
  return (
    <Section title="Notowania" aside={quotes && <Age answer={answer} seen={quotes} />}>
      <Loaded answer={answer}>
        {({ quotes, now }) =>
          quotes === null || quotes.rows.length === 0 ? (
            <Empty>Notowania pojawią się, gdy program handlowy połączy się z MetaTraderem.</Empty>
          ) : (
            <div className={quotes.stale ? "old" : undefined}>
              {closed && <p className="note">Rynek jest zamknięty, dlatego nie ma nowych notowań.</p>}
              <Table
                name="Notowania"
                rows={quotes.rows}
                id={(q) => q.market}
                columns={[
                  {
                    head: "Rynek i handel",
                    cell: (q) => (
                      <>
                        {name(q)}{" "}
                        <span className="below">
                          <Tag tone={q.state ? "idle" : "good"}>
                            <span className="note">
                              {q.state ? commas(inHours(q.state)) : "handel możliwy"}
                            </span>
                          </Tag>
                        </span>
                      </>
                    ),
                  },
                  { head: "Rodzaj", cell: (q) => (q.group ? words.GROUP[q.group] : "nieznany"), wide: true },
                  {
                    head: "Sprzedaż",
                    cell: (q) => price(q.bid, priceDigits(q.bid ?? 0)),
                    figure: true,
                    wide: true,
                  },
                  { head: "Kupno", cell: (q) => price(q.ask, priceDigits(q.ask ?? 0)), figure: true },
                  { head: "Spread", cell: (q) => spread(q.spread, q.ask), figure: true },
                  {
                    head: "Zwykły spread",
                    cell: (q) => spread(q.usual_spread, q.ask),
                    figure: true,
                    wide: true,
                  },
                ]}
                details={(q) => (
                  <Facts
                    rows={[
                      ["Nazwa u brokera", q.symbol],
                      ["Cena sprzedaży", price(q.bid, priceDigits(q.bid ?? 0))],
                      ["Cena kupna", price(q.ask, priceDigits(q.ask ?? 0))],
                      ["Zwykły spread o tej porze", spread(q.usual_spread, q.ask)],
                      [
                        "Ostatnie notowanie",
                        q.quote_time ? moment(q.quote_time, Date.parse(now), { seconds: true }) : "nie było",
                      ],
                      [
                        "Najbliższa ważna publikacja",
                        q.next_release ? moment(q.next_release, Date.parse(now)) : "nieznana",
                      ],
                    ]}
                  />
                )}
              />
            </div>
          )
        }
      </Loaded>
    </Section>
  );
}

function Scan() {
  const answer = useAnswer("/api/markets");
  const currency = useAnswer("/api/overview").data?.origin.currency ?? null;
  const scan = answer.data?.scan;
  return (
    <Section title="Przegląd rynków" aside={scan && <Age answer={answer} seen={scan} />}>
      <Loaded answer={answer}>
        {({ scan }) =>
          scan === null ? (
            <Empty replay={LEFT_OUT}>
              Pierwszy przegląd pojawi się, gdy zbierze się dość historii notowań, zwykle w ciągu kilku minut
              od startu.
            </Empty>
          ) : (
            <>
              <p className="note">
                Ocena od 0 do 100 mówi, czy rynek jest teraz tani i żywy. To nie jest prognoza. „Nie” niczego
                nie blokuje: o każdym zleceniu rozstrzyga bramka, a ocena ustala tylko kolejność, gdy kilka
                sygnałów przychodzi naraz.
                <span className="wide"> „Rynek teraz” to sam opis, niczego nie otwiera ani nie blokuje.</span>
              </p>
              <Table
                name="Przegląd rynków"
                rows={scan.rows}
                id={(r) => `${r.market} ${r.symbol}`}
                columns={[
                  { head: "Rynek", cell: name },
                  {
                    head: "Nadaje się",
                    cell: (r) =>
                      r.eligible ? (
                        <Tag tone="good">tak</Tag>
                      ) : (
                        <Tag tone="idle">
                          nie<span className="note">{commas(r.reasons[0] ?? "")}</span>
                        </Tag>
                      ),
                  },
                  {
                    head: "Rynek teraz",
                    cell: (r) => (r.metrics.regime ? words.REGIME[r.metrics.regime] : "nieznany"),
                    wide: true,
                  },
                  {
                    head: "Koszt w\u00a0R",
                    cell: (r) => number(r.metrics.cost_r, 3),
                    figure: true,
                    wide: true,
                  },
                  { head: "Ocena", cell: (r) => count(r.score), figure: true },
                ]}
                details={(r) => <ScanDetails row={r} currency={currency} />}
              />
            </>
          )
        }
      </Loaded>
    </Section>
  );
}

function ScanDetails({ row, currency }: { row: Schemas["ScanRow"]; currency: string | null }) {
  const m = row.metrics;
  const times = m.spread_ratio === null ? "" : `, ${number(m.spread_ratio, 1)} raza tyle co zwykle`;
  return (
    <>
      {row.reasons.length > 0 && (
        <ul className="checks">
          {row.reasons.map((reason) => (
            <li key={reason}>
              <Mark tone="idle" /> {commas(reason)}
            </li>
          ))}
        </ul>
      )}
      <Facts
        rows={[
          ["Nazwa u brokera", row.symbol],
          ["Koszt wejścia i wyjścia", m.cost_r === null ? "nieznany" : `${number(m.cost_r, 3)} R`],
          ["Spread teraz", spread(m.spread, m.stop && m.stop * 200) + times],
          ["Zwykły spread", spread(m.usual_spread, m.stop && m.stop * 200)],
          ["Typowy stop loss", spread(m.stop, m.stop && m.stop * 200)],
          ["Średni dzienny zakres", m.range_pct === null ? "nieznany" : `${number(m.range_pct, 2)}% ceny`],
          [
            "Zmienność na tle roku",
            m.range_rank === null ? "nieznana" : `większa niż w ${share(m.range_rank, { places: 0 })} dni`,
          ],
          [
            "Rynek teraz",
            m.regime
              ? `${words.REGIME[m.regime]}; to sam opis, niczego nie otwiera ani nie blokuje`
              : "nieznany",
          ],
          ["Najmniejsza pozycja ryzykuje", amount(m.min_risk, currency)],
          ["Wolno zaryzykować", amount(m.budget, currency)],
          ["Historia", m.days === null ? "nieznana" : `${count(m.days)} dni`],
        ]}
      />
    </>
  );
}

// -- calendar ------------------------------------------------------------------------------------

function Calendar() {
  const answer = useAnswer("/api/calendar");
  return (
    <>
      <Section title="Przerwy w handlu">
        <Loaded answer={answer}>{(calendar) => <Pauses calendar={calendar} />}</Loaded>
      </Section>
      <Section title="Kalendarz publikacji">
        <Loaded answer={answer}>{(calendar) => <Releases calendar={calendar} />}</Loaded>
      </Section>
    </>
  );
}

const concerned = (b: Schemas["Blackout"]) => b.symbols.map((s) => words.market(s)).join(", ") || "wszystkie";

function Pauses({ calendar }: { calendar: Body<"/api/calendar"> }) {
  const { blackouts, missing } = calendar;
  const now = Date.parse(calendar.now);
  return (
    <>
      {missing.length > 0 && (
        <p className="warning">
          <Mark tone="bad" /> W kalendarzu programu brakuje: {missing.join(", ")}. Dopóki ktoś tego nie
          uzupełni, system nie otwiera pozycji.
        </p>
      )}
      {blackouts.length === 0 ? (
        <Empty replay="W odtwarzaniu historii tej listy nie ma, ale handel i tak omija ważne publikacje: zna je z kalendarza programu.">
          Nie ma zaplanowanych przerw. Pojawią się same przed ważnymi publikacjami.
        </Empty>
      ) : (
        <Table
          name="Przerwy w handlu"
          rows={blackouts}
          id={(b) => b.id}
          columns={[
            {
              head: "Kiedy",
              cell: (b) =>
                b.active ? (
                  <Tag tone="warn">trwa do {moment(b.stop, now)}</Tag>
                ) : (
                  period(b.start, b.stop, now)
                ),
            },
            { head: "Powód", cell: (b) => words.release(b.reason) },
            { head: "Rynki", cell: concerned, wide: true },
            { head: "Kto dodał", cell: (b) => words.origin(b.source), wide: true },
          ]}
          details={(b) => (
            <Facts
              rows={[
                ["Od", moment(b.start, now)],
                ["Do", moment(b.stop, now)],
                ["Rynki", concerned(b)],
                ["Kto dodał", words.origin(b.source)],
              ]}
            />
          )}
        />
      )}
    </>
  );
}

function Entry({ of: e, now }: { of: Schemas["CalendarEvent"]; now: number }) {
  return (
    <Facts
      rows={[
        ["Waluta", e.country],
        ["Ważność według źródła", words.impact(e.impact)],
        ["Źródło", words.origin(e.source)],
        ["Zapisane w systemie", moment(e.fetched, now)],
      ]}
    />
  );
}

function Releases({ calendar }: { calendar: Body<"/api/calendar"> }) {
  const { events, sources } = calendar;
  const now = Date.parse(calendar.now);
  const ours = events.filter((e) => e.source === "official" && Date.parse(e.time) >= now);
  const others = events.filter((e) => e.source !== "official");
  const compared = !use(Replayed);
  return (
    <>
      <p className="note">Te publikacje poruszają wszystkimi rynkami naraz, więc system omija je z daleka.</p>
      {ours.length === 0 ? (
        <Empty replay={LEFT_OUT}>
          Lista jest pusta. Wypełni ją proces „zbieranie notowań”, gdy tylko ruszy.
        </Empty>
      ) : (
        <Table
          name="Ważne publikacje"
          rows={ours}
          id={(e) => `${e.time} ${e.title}`}
          columns={[
            { head: "Kiedy", cell: (e) => moment(e.time, now) },
            { head: "Co", cell: (e) => <b>{e.title}</b> },
            { head: "Za", cell: (e) => until(e.time, now), figure: true },
          ]}
          details={(e) => <Entry of={e} now={now} />}
        />
      )}
      {others.length > 0 && (
        <Fold title={`Listy innych źródeł (${count(others.length)})`}>
          {() => (
            <Table
              name="Listy innych źródeł"
              rows={others}
              id={(e) => `${e.source} ${e.time} ${e.country} ${e.title}`}
              columns={[
                { head: "Kiedy", cell: (e) => moment(e.time, now) },
                { head: "Waluta", cell: (e) => e.country },
                { head: "Co", cell: (e) => e.title },
                { head: "Ważność", cell: (e) => words.impact(e.impact), wide: true },
                { head: "Źródło", cell: (e) => words.origin(e.source), wide: true },
              ]}
              details={(e) => <Entry of={e} now={now} />}
            />
          )}
        </Fold>
      )}
      {compared && (
        <ul className="log">
          {sources.map((s) => (
            <li key={s.name}>
              <Mark tone={s.problem ? "warn" : s.as_of ? "good" : "idle"} />
              <span>
                Porównanie z listą {s.label}:{" "}
                {s.problem ? "ostatnio się nie udało" : s.as_of ? "udane" : "jeszcze go nie było"}
                {s.problem && <span className="note">{commas(s.problem)}</span>}
              </span>
              <span className="note">{s.as_of && ago((now - Date.parse(s.as_of)) / 1000)}</span>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}
