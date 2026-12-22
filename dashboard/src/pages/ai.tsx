/** What the language models wrote and what they cost. They advise; the program acts on none of it. */

import { type ReactNode, use } from "react";
import { type Body, type Schemas, useAnswer } from "../api";
import { ago, date, day, moment, period } from "../clock";
import { amount, commas, count, plural } from "../numbers";
import {
  Empty,
  Facts,
  Fold,
  LEFT_OUT,
  Loaded,
  Mark,
  Raw,
  Replayed,
  Said,
  Section,
  Table,
  Tag,
} from "../parts";
import * as words from "../words";

type Ai = Body<"/api/ai">;
type Report = Schemas["AiReport"];

export function AiPage() {
  const answer = useAnswer("/api/ai");
  return (
    <>
      <h1>AI</h1>
      <p className="lead">
        Modele językowe czytają i radzą. Nie składają zleceń, nie zmieniają limitów ani strategii. Jedyne, co
        mogą zrobić same, to dodać przerwę w handlu.
      </p>
      <Loaded answer={answer}>{(ai) => <Everything ai={ai} />}</Loaded>
    </>
  );
}

function Everything({ ai }: { ai: Ai }) {
  const now = Date.parse(ai.now);
  return (
    <>
      {!ai.enabled ? (
        <p className="warning">Agenci są wyłączeni w ustawieniach. System handluje bez nich tak samo.</p>
      ) : (
        !ai.key_present && (
          <p className="warning">
            Na serwerze nie ma klucza do modeli, więc agenci nic nie robią. System handluje bez nich tak samo.
          </p>
        )
      )}
      <Section title="Czeka na Ciebie">
        <Proposals proposals={ai.proposals} now={now} />
      </Section>
      {Object.entries(words.ROLE).map(([role, { name, job }]) => {
        const run = ai.runs.find((r) => r.role === role);
        const report = ai.reports.find((r) => r.role === role);
        return (
          <Section key={role} title={name} aside={<LastRun run={run} now={now} />}>
            <p className="note">Ten agent {job}.</p>
            {/* the reason of a failure, or why there is no newer report */}
            {run && <Facts rows={[["Ostatnia praca", commas(run.text.replace(`${role}: `, ""))]]} />}
            <Written report={report} now={now} />
            {report && (
              <Fold title="Poprzednie raporty">{() => <Earlier than={report} now={now} />}</Fold>
            )}
          </Section>
        );
      })}
      <Section title="Koszty" aside={<span className="note">w dolarach</span>}>
        <Costs ai={ai} />
      </Section>
    </>
  );
}

function LastRun({ run, now }: { run: Schemas["AiRun"] | undefined; now: number }) {
  const replay = use(Replayed);
  if (!run) return replay ? null : <span className="note">jeszcze nie pracował</span>;
  const when = ago((now - Date.parse(run.time)) / 1000);
  return run.ok === false ? (
    <Tag tone="warn">nie udało się {when}</Tag>
  ) : (
    <span className="note">pracował {when}</span>
  );
}

function Proposals({ proposals, now }: { proposals: Schemas["Proposal"][]; now: number }) {
  if (proposals.length === 0)
    return (
      <Empty replay={LEFT_OUT}>
        Agent od pomysłów niczego jeszcze nie zaproponował. Robi to najwyżej raz w tygodniu.
      </Empty>
    );
  const waiting = proposals.filter((p) => p.status === "NEW");
  const decided = proposals.filter((p) => p.status !== "NEW");
  return (
    <>
      {waiting.length === 0 && <Empty>Nic teraz nie czeka na decyzję.</Empty>}
      {waiting.map((p) => (
        <article key={p.id}>
          <Idea of={p} />
          <p className="note">
            Propozycja {p.id}, {words.origin(p.source)}, {moment(p.time, now)}. Decyzja na serwerze:{" "}
            <code>desk proposals accept {p.id}</code> albo <code>desk proposals reject {p.id}</code>. Przyjęta
            tylko czeka na badanie, nic jeszcze nie handluje.
          </p>
        </article>
      ))}
      {decided.length > 0 && (
        <Fold title={`Rozstrzygnięte (${decided.length})`}>
          {() => (
            <Table
              name="Rozstrzygnięte propozycje"
              rows={decided}
              id={(p) => p.id}
              columns={[
                { head: "Nr", cell: (p) => String(p.id) },
                { head: "Pomysł", cell: (p) => (p.hypothesis ? family(p.hypothesis.family) : p.kind) },
                { head: "Decyzja", cell: (p) => words.PROPOSAL[p.status] },
              ]}
              details={(p) => (
                <>
                  <Idea of={p} />
                  <Facts
                    rows={[
                      ["Kto zaproponował", `${words.origin(p.source)}, ${moment(p.time, now)}`],
                      ["Kto zdecydował", p.decided_by ? words.actor(p.decided_by) : "nieznane"],
                      ["Kiedy", p.decided_at ? moment(p.decided_at, now) : "nieznane"],
                      ["Uzasadnienie", p.note || "nie podano"],
                    ]}
                  />
                </>
              )}
            />
          )}
        </Fold>
      )}
    </>
  );
}

const family = (code: string) => words.FAMILY[code]?.name ?? code;

function Idea({ of }: { of: Schemas["Proposal"] }) {
  if (!of.hypothesis) return <Raw value={of.payload} />;
  return <Hypothesis of={of.hypothesis} />;
}

function Hypothesis({ of }: { of: Schemas["AiHypothesis"] }) {
  return (
    <p>
      <b>{family(of.family)}</b>, {words.settings(of.params)}. {of.reason}
    </p>
  );
}

// -- reports -------------------------------------------------------------------------------------

function Written({ report, now }: { report: Report | undefined; now: number }) {
  if (!report)
    return (
      <Empty replay={LEFT_OUT}>
        Nie ma jeszcze raportu. Pojawi się po pierwszej udanej pracy tego agenta.
      </Empty>
    );
  return (
    <article>
      <p className="note">
        {report.session ? `Sesja ${day(report.session, now)}, napisane ` : "Napisane "}
        {moment(report.time, now)}
      </p>
      {report.summary && <p>{report.summary}</p>}
      {report.claims.map((c, i) => (
        <Quoted key={i} text={c.text} quote={c.quote} item={c.item} now={now} />
      ))}
      {report.blackouts.map((b, i) => (
        <Quoted
          key={i}
          text={
            <>
              <b>Przerwa w handlu</b> {period(b.start, b.stop, now)}: {b.reason}
            </>
          }
          quote={b.quote}
          item={b.item}
          now={now}
        />
      ))}
      {report.findings.map((f, i) => (
        <div className="finding" key={i}>
          <p>
            <Tag tone={f.severity === "high" ? "bad" : f.severity === "medium" ? "warn" : "idle"}>
              {words.WEIGHT[f.severity]}
            </Tag>{" "}
            {f.text}
          </p>
          {f.events.length > 0 && (
            <Fold
              title={`Na czym się opiera: ${plural(f.events.length, "wpis", "wpisy", "wpisów")} w dzienniku`}
            >
              {() => (
                <ul className="log">
                  {f.events.map((e) => (
                    <li key={e.id}>
                      <time className="note">{moment(e.time, now)}</time>
                      <span>
                        {e.text}{" "}
                        <span className="note">
                          {e.kind}, {e.id}
                        </span>
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </Fold>
          )}
        </div>
      ))}
      {report.hypotheses.map((h, i) => (
        <Hypothesis key={i} of={h} />
      ))}
      {report.caveat && (
        <p className="warning">
          <Said>{report.caveat}</Said>
        </p>
      )}
      {report.discarded > 0 && (
        <p className="note">
          Stwierdzenia modelu odrzucone przez program, bo bez pokrycia w danych: {count(report.discarded)}.
        </p>
      )}
      <Fold title="Źródła i cały zapis">
        {() => (
          <>
            {report.items.length > 0 && (
              <ul className="log">
                {report.items.map((item) => (
                  <li key={item.id}>
                    <Source item={item} now={now} />
                  </li>
                ))}
              </ul>
            )}
            <Facts
              rows={[
                ["Model", report.model],
                ["Numer raportu", String(report.id)],
              ]}
            />
            <Raw value={report.content} />
          </>
        )}
      </Fold>
    </article>
  );
}

/** Long texts that few will read again, so they are loaded only when somebody unfolds them. */
function Earlier({ than, now }: { than: Report; now: number }) {
  const answer = useAnswer("/api/reports", { role: than.role });
  return (
    <Loaded answer={answer}>
      {({ rows }) => {
        const earlier = rows.filter((r) => r.id < than.id);
        if (earlier.length === 0) return <Empty>Ten agent nie napisał jeszcze innego raportu.</Empty>;
        return earlier.map((r) => {
          const written = r.session ? `Sesja ${day(r.session, now)}` : moment(r.time, now);
          return (
            <Fold key={r.id} title={`${written}, koszt ${amount(r.cost, "USD", 3)}`}>
              {() => <Written report={r} now={now} />}
            </Fold>
          );
        });
      }}
    </Loaded>
  );
}

interface QuotedProps {
  text: ReactNode;
  quote: string;
  item: Schemas["AiItem"] | null;
  now: number;
}

function Quoted({ text, quote, item, now }: QuotedProps) {
  return (
    <div className="finding">
      <p>{text}</p>
      <blockquote lang="en">{quote}</blockquote>
      {item && <Source item={item} now={now} />}
    </div>
  );
}

function Source({ item, now }: { item: Schemas["AiItem"]; now: number }) {
  // the address comes from outside; anything but a web page stays plain text
  const safe = item.url && /^https?:\/\//.test(item.url);
  return (
    <span className="note">
      {item.source}
      {item.published && `, ${date(item.published, now)}`}:{" "}
      {safe ? (
        <a href={item.url!} target="_blank" rel="noopener noreferrer" lang="en">
          {item.title}
        </a>
      ) : (
        <span lang="en">{item.title}</span>
      )}
    </span>
  );
}

// -- costs ---------------------------------------------------------------------------------------

function Costs({ ai }: { ai: Ai }) {
  const { today, today_limit, month, month_limit } = ai.spending;
  return (
    <>
      <Facts
        rows={[
          ["Dzisiaj", `${amount(today, null)} z ${amount(today_limit, null)}`],
          ["W tym miesiącu", `${amount(month, null)} z ${amount(month_limit, null)}`],
        ]}
      />
      <p className="note">
        Limitu nie da się przekroczyć: gdy się skończy, agenci czekają, a handel idzie dalej.
      </p>
      {ai.usage.length === 0 ? (
        <Empty>W tym miesiącu nie było jeszcze żadnego pytania do modelu.</Empty>
      ) : (
        <Table
          name="Pytania do modeli w tym miesiącu"
          rows={ai.usage}
          id={(u) => `${u.role} ${u.model}`}
          columns={[
            {
              head: "Agent",
              cell: (u) => (
                <>
                  {words.ROLE[u.role]?.name ?? u.role} {u.failed > 0 && <Mark tone="warn" />}
                </>
              ),
            },
            { head: "Pytania", cell: (u) => count(u.calls), figure: true },
            { head: "Nieudane", cell: (u) => count(u.failed), figure: true, wide: true },
            { head: "Przeczytane tokeny", cell: (u) => count(u.input_tokens), figure: true, wide: true },
            { head: "Napisane tokeny", cell: (u) => count(u.output_tokens), figure: true, wide: true },
            { head: "Koszt", cell: (u) => amount(u.cost, null, 3), figure: true },
          ]}
          details={(u) => (
            <Facts
              rows={[
                ["Model", u.model],
                ["Nieudane", count(u.failed)],
                ["Przeczytane tokeny", count(u.input_tokens)],
                ["Napisane tokeny", count(u.output_tokens)],
              ]}
            />
          )}
        />
      )}
    </>
  );
}
