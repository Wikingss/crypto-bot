/** Why the desk traded, and why it did not. */

import { useState } from "react";
import { type Schemas, useAnswer } from "../api";
import { day, hour, inWarsaw, moment, sessionOf } from "../clock";
import { amount, commas, lots, price, priceDigits } from "../numbers";
import { Choice, Empty, Facts, Loaded, Mark, Section, Table, Tag, usePages } from "../parts";
import * as words from "../words";

type Decision = Schemas["Decision"];
type Only = "all" | "accepted" | "refused";

export function DecisionsPage() {
  const [only, setOnly] = useState<Only>("all");
  return (
    <>
      <h1>Decyzje</h1>
      <p className="lead">
        Każdy sygnał strategii przechodzi przez bramkę. Jeden niespełniony warunek wystarczy, żeby zlecenie
        nie powstało.
      </p>
      <div className="filters">
        <Choice
          name="Które decyzje"
          value={only}
          options={[
            ["all", "wszystkie"],
            ["accepted", "przyjęte"],
            ["refused", "odrzucone"],
          ]}
          onChange={setOnly}
        />
      </div>
      <List key={only} only={only} />
    </>
  );
}

function List({ only }: { only: Only }) {
  const query = only === "all" ? {} : { only };
  const { answer, rows, more } = usePages("/api/decisions", query, (d) => d.id);
  return (
    <Section title="Sygnały, od najnowszego">
      <Loaded answer={answer}>
        {({ now }) =>
          rows.length === 0 ? (
            <Empty>
              {only === "all"
                ? "Żadna strategia nie dała jeszcze sygnału. Zwykle zdarza się to kilka razy w ciągu sesji."
                : "Takiej decyzji jeszcze nie było."}
            </Empty>
          ) : (
            <>
              <Table
                name="Decyzje bramki"
                rows={rows}
                id={(d) => d.id}
                // the list goes on when the mode is changed, and nobody may take one account for the other
                group={(d) => `Sesja ${day(sessionOf(d.time), Date.parse(now))}, ${words.MODE[d.mode]}`}
                columns={[
                  { head: "Czas", cell: (d) => hour(d.time) },
                  {
                    head: "Rynek",
                    cell: (d) => (
                      <>
                        <b>{words.market(d.market, d.symbol ?? "nieznany")}</b> {d.side && words.side(d.side)}
                      </>
                    ),
                  },
                  { head: "Strategia", cell: (d) => words.strategy(d.strategy_id), wide: true },
                  { head: "Decyzja", cell: (d) => <Answer of={d} /> },
                  { head: "Dalej", cell: (d) => (d.state ? words.STATE[d.state] : ""), wide: true },
                ]}
                details={(d) => <Details of={d} now={Date.parse(now)} />}
              />
              {more}
            </>
          )
        }
      </Loaded>
    </Section>
  );
}

function Answer({ of }: { of: Decision }) {
  if (of.ok === null) return "nieznana";
  if (of.ok) return <Tag tone="good">przyjęty</Tag>;
  const failed = of.checks.filter((c) => c.ok === false).map((c) => c.label);
  return (
    <Tag tone="idle">
      odrzucony<span className="note">{failed.length > 0 && failed.join(", ")}</span>
    </Tag>
  );
}

function Details({ of: d, now }: { of: Decision; now: number }) {
  const running = useAnswer("/api/overview").data?.origin;
  // the journal has none; that of the running account belongs to the decisions of its own mode
  const currency = d.mode === running?.mode ? running.currency : null;
  // the reason for a refusal first, then everything that was in order
  const checks = [...d.checks].sort((a, b) => Number(a.ok) - Number(b.ok));
  return (
    <>
      <ul className="checks">
        {checks.map((c) => (
          <li key={c.name}>
            <Mark tone={c.ok === null ? "idle" : c.ok ? "good" : "bad"} />
            <span>
              {c.label || "warunek bez nazwy"}
              {/* the name that the journal and the specification use */}
              <code className="wide">{c.name}</code>
              <span className="note">{commas(inWarsaw(c.detail, d.time))}</span>
            </span>
          </li>
        ))}
      </ul>
      {d.orders.length > 0 && (
        <ul className="log">
          {d.orders.map((o, i) => (
            <li key={i}>
              <time className="note">{moment(o.time, now, { seconds: true })}</time>
              <span>
                {o.action === "open" ? "Otwarcie" : o.action === "close" ? "Zamknięcie" : "Zlecenie"}
                {": "}
                {o.outcome ? words.OUTCOME[o.outcome] : "wynik nieznany"}
                {o.price !== null && `, ${lots(o.volume)} lota po ${price(o.price, priceDigits(o.price))}`}
                <span className="note">
                  {o.message}
                  {o.code !== null && ` (kod ${o.code})`}
                </span>
              </span>
            </li>
          ))}
        </ul>
      )}
      <Facts
        rows={[
          ["Strategia", d.strategy_id ? `${words.strategy(d.strategy_id)} (${d.strategy_id})` : "nieznana"],
          ["Świeca zamknięta", d.signal_time ? moment(d.signal_time, now, { seconds: true }) : "nieznane"],
          [
            "Policzona wielkość",
            d.volume === null ? "nieznana" : d.volume > 0 ? `${lots(d.volume)} lota` : "żadna",
          ],
          ["Ryzyko", d.risk === null ? "nieznane" : d.risk > 0 ? amount(d.risk, currency) : "żadne"],
          ["Dalej", d.state ? words.STATE[d.state] : "zlecenie nie powstało"],
          ["Tryb", words.MODE[d.mode]],
          ["Nazwa u brokera", d.symbol ?? "nieznana"],
          ["Numer w dzienniku", `${d.id}${d.intent_id ? `, ${d.intent_id}` : ""}`],
        ]}
      />
    </>
  );
}
