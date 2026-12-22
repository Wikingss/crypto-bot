/** What may trade, how it does here, and what the lab found out about it. */

import { type Schemas, useAnswer } from "../api";
import { moment } from "../clock";
import { commas, count, inCurrency } from "../numbers";
import { Empty, Facts, Fold, Loaded, Mark, Money, Origin, Section, Table, Tag } from "../parts";
import type { Tone } from "../verdict";
import * as words from "../words";
import { LabReport } from "./lab";
import { FIGURES } from "./results";

type Strategy = Schemas["Strategy"];

const TONE: Record<Schemas["StrategyStatus"], Tone> = {
  APPROVED: "good",
  EXPERIMENT: "idle",
  SUSPENDED: "warn",
  RESEARCH: "idle",
  RETIRED: "idle",
};

export function StrategiesPage() {
  const answer = useAnswer("/api/strategies");
  return (
    <>
      <h1>Strategie</h1>
      <Section title="W użyciu">
        <Loaded answer={answer}>
          {({ rows, former, origin, now, experiments }) => {
            const used = rows.filter((s) => s.status !== "RETIRED" && s.status !== "RESEARCH");
            const rest = rows.filter((s) => !used.includes(s));
            const table = (name: string, list: Strategy[]) => (
              <Register name={name} rows={list} currency={origin.currency} now={Date.parse(now)} />
            );
            return (
              <>
                {used.length === 0 ? (
                  <Empty>
                    Żadna strategia nie jest w użyciu. Program handlowy bierze je z raportu z badań, na
                    początku każdego dnia.
                  </Empty>
                ) : (
                  <>
                    <Origin of={origin} />
                    {table("Strategie w użyciu", used)}
                    <p className="note">
                      „Na próbę” znaczy: bez dowodu, że zarabia.{" "}
                      {experiments
                        ? "Takie strategie mogą handlować także na rachunku demo."
                        : "Na rachunku demo takie strategie teraz nie handlują, w symulacji tak."}
                    </p>
                  </>
                )}
                {rest.length > 0 && (
                  <Fold title={`Nieużywane (${rest.length})`}>
                    {() => table("Strategie nieużywane", rest)}
                  </Fold>
                )}
                {former.length > 0 && (
                  <Fold title={`Spoza listy, ale z wynikami (${former.length})`}>
                    {() => (
                      <Traded
                        name="Strategie spoza listy"
                        rows={former}
                        currency={origin.currency}
                        now={Date.parse(now)}
                      />
                    )}
                  </Fold>
                )}
                {origin.source !== "replay" && (
                  <Fold title={origin.mode === "DEMO" ? "Wyniki w symulacji" : "Wyniki na rachunku demo"}>
                    {() => <Elsewhere mode={origin.mode === "DEMO" ? "DRY_RUN" : "DEMO"} />}
                  </Fold>
                )}
              </>
            );
          }}
        </Loaded>
      </Section>
      <Research />
    </>
  );
}

interface RegisterProps {
  name: string;
  rows: Strategy[];
  currency: string | null;
  now: number;
}

function Register({ name, rows, currency, now }: RegisterProps) {
  return (
    <Table
      name={name}
      rows={rows}
      id={(s) => s.id}
      columns={[
        {
          head: "Strategia",
          cell: (s) => (
            <>
              <b>{words.strategy(s.id)}</b>{" "}
              <span className="note below">{s.symbols.map((m) => words.market(m)).join(", ")}</span>
            </>
          ),
        },
        { head: "Stan", cell: (s) => <Tag tone={TONE[s.status]}>{words.STATUS[s.status]}</Tag> },
        { head: "Transakcje", cell: (s) => count(s.live.trades), figure: true, wide: true },
        {
          head: "Średnio w\u00a0R",
          cell: (s) => <Money value={s.live.expectancy_r} currency={null} />,
          figure: true,
          wide: true,
        },
        {
          head: inCurrency("Wynik", currency),
          cell: (s) => <Money value={s.live.net} currency={null} />,
          figure: true,
        },
      ]}
      details={(s) => (
        <>
          <p>{words.FAMILY[s.family]?.idea}</p>
          {!s.current && (
            <p className="warning">
              <Mark tone="warn" /> Program zmienił się od badania, więc ta strategia nie handluje, dopóki nie
              zostanie zbadana jeszcze raz.
            </p>
          )}
          <Facts
            rows={[
              ["Dlaczego ma ten stan", commas(s.reason)],
              ["Werdykt badania", s.verdict ? words.VERDICT[s.verdict] : "nieznane"],
              ["Stan od", moment(s.updated, now)],
              ["Ustawienia", words.settings(s.params)],
              ["Wersja", String(s.version)],
              ["Odcisk zbadanego kodu", s.fingerprint],
              ["Nazwa w programie", s.id],
            ]}
          />
          <Live of={s} currency={currency} now={now} />
        </>
      )}
    />
  );
}

type Result = Pick<Strategy, "id" | "live" | "last_trade">;

/** What strategies have earned, whatever may become of them. */
function Traded({ name, rows, currency, now }: Omit<RegisterProps, "rows"> & { rows: Result[] }) {
  return (
    <Table
      name={name}
      rows={rows}
      id={(s) => s.id}
      columns={[
        { head: "Nazwa", cell: (s) => words.strategy(s.id) },
        { head: "Transakcje", cell: (s) => count(s.live.trades), figure: true },
        {
          head: inCurrency("Wynik", currency),
          cell: (s) => <Money value={s.live.net} currency={null} />,
          figure: true,
        },
      ]}
      details={(s) => <Live of={s} currency={currency} now={now} />}
    />
  );
}

/** Results in the other mode. After the change to the demo account those of the simulation are still wanted. */
function Elsewhere({ mode }: { mode: Schemas["Mode"] }) {
  const answer = useAnswer("/api/strategies", { mode });
  return (
    <Loaded answer={answer}>
      {({ rows, former, origin, now }) => {
        const traded = [...rows, ...former].filter((s) => s.live.trades > 0);
        if (traded.length === 0) return <Empty>W tym trybie nie ma jeszcze zamkniętej transakcji.</Empty>;
        return (
          <>
            <Origin of={origin} />
            <Traded
              name={`Wyniki strategii: ${words.MODE[mode]}`}
              rows={traded}
              currency={origin.currency}
              now={Date.parse(now)}
            />
          </>
        );
      }}
    </Loaded>
  );
}

interface LiveProps {
  of: Result;
  currency: string | null;
  now: number;
}

function Live({ of, currency, now }: LiveProps) {
  if (of.live.trades === 0) return <Empty>Nie zamknęła jeszcze żadnej transakcji.</Empty>;
  return (
    <Facts
      rows={[
        ["Ostatnia transakcja", of.last_trade ? moment(of.last_trade, now) : "nieznana"],
        ...FIGURES(currency).map(([name, show]) => [name, show(of.live)] as const),
      ]}
    />
  );
}

function Research() {
  const answer = useAnswer("/api/lab");
  return (
    <Loaded answer={answer}>
      {({ report, problem, now }) =>
        problem ? (
          <Section title="Badania">
            <p className="warning">
              <Mark tone="warn" /> {problem}
            </p>
          </Section>
        ) : report ? (
          <LabReport report={report} now={Date.parse(now)} />
        ) : (
          <Section title="Badania">
            <Empty>Raport pojawi się po pierwszym badaniu strategii na danych z przeszłości.</Empty>
          </Section>
        )
      }
    </Loaded>
  );
}
