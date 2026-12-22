/** Everything that somebody should have a look at. */

import { dateOf, day, hour, moment } from "../clock";
import { Empty, Facts, Loaded, Raw, Section, Table, Tag, usePages } from "../parts";
import * as words from "../words";

export function AlertsPage() {
  const { answer, rows, more } = usePages("/api/alerts", {}, (a) => a.id);
  return (
    <>
      <h1>Alerty</h1>
      <p className="lead">
        Gdy powiadomienia są włączone, na telefon idą wszystkie alarmy („Trading desk: ALARM”), bo wymagają
        reakcji, i najważniejsze ostrzeżenia („Trading desk”). Pozostałe ostrzeżenia zostają w panelu.
      </p>
      <Section title="Od najnowszego">
        <Loaded answer={answer}>
          {({ now }) =>
            rows.length === 0 ? (
              <Empty>W dzienniku nie ma jeszcze żadnego ostrzeżenia ani alarmu. Pojawią się tu same.</Empty>
            ) : (
              <>
                <Table
                  name="Alerty, od najnowszego"
                  rows={rows}
                  id={(a) => a.id}
                  // not by sessions: those begin at 23:00, and what happened last night was not tomorrow
                  group={(a) => day(dateOf(a.time), Date.parse(now))}
                  columns={[
                    { head: "Czas", cell: (a) => hour(a.time) },
                    {
                      head: "Co się stało",
                      cell: (a) => (
                        <>
                          <Tag tone={a.severity === "critical" ? "bad" : "warn"}>
                            {a.severity === "critical" ? "alarm" : "ostrzeżenie"}
                          </Tag>{" "}
                          <span className="clamp">{words.alert(a)}</span>
                        </>
                      ),
                    },
                    { head: "Kto zapisał", cell: (a) => words.actor(a.actor), wide: true },
                  ]}
                  details={(a) => (
                    <>
                      <p>{words.alert(a)}</p>
                      <Facts
                        rows={[
                          ["Kiedy", moment(a.time, Date.parse(now), { seconds: true })],
                          ["Kto zapisał", words.actor(a.actor)],
                          ["Czego dotyczy", a.ref || "nie podano"],
                          ["Rodzaj i numer wpisu", `${a.kind}, ${a.id}`],
                        ]}
                      />
                      <Raw value={a.payload} />
                    </>
                  )}
                />
                {more}
              </>
            )
          }
        </Loaded>
      </Section>
    </>
  );
}
