/** The first page: is it working, how much today and on average, what is open, is anything wrong. */

import { use } from "react";
import { type Body, type Schemas, useAnswer } from "../api";
import { DailyChart } from "../charts/daily";
import { ago, day, hour, moment, span } from "../clock";
import { KillSwitch } from "../kill";
import { amount, commas, count, inCurrency, lots, plural, price, priceDigits, result } from "../numbers";
import { Age, type Column, Empty, Facts, Judged, Loaded, Mark, Money, Said, Section, Table, Tag, money, useAge } from "../parts";
import { type Tone, type Verdict, trusted } from "../verdict";
import * as words from "../words";

type Overview = Body<"/api/overview">;

export function NowPage() {
  const verdict = use(Judged);
  const answer = useAnswer("/api/overview");
  const age = useAge(answer);
  const overview = answer.data;
  const old = trusted(overview, age) ? "" : "old";
  return (
    <>
      <State verdict={verdict} overview={overview} />
      {overview && (
        <>
          <Headline overview={overview} old={old} />
          <OpenPositions />
          <Unsettled />
          <LatestAlerts />
          <LastSessions overview={overview} />
          <div className="columns">
            <Limits overview={overview} old={old} />
            <AccountAndTerminal overview={overview} old={old} />
            {overview.origin.source !== "replay" && <Machinery overview={overview} />}
          </div>
        </>
      )}
    </>
  );
}

function State({ verdict, overview }: { verdict: Verdict; overview: Overview | null }) {
  return (
    <div className={`state ${verdict.tone}`}>
      <Mark tone={verdict.tone} />
      <div role={verdict.tone === "bad" ? "alert" : "status"}>
        <h1>{verdict.title}</h1>
        {verdict.reasons.map((reason) => (
          <p key={reason} className="clamp">
            <Said>{reason}</Said>
          </p>
        ))}
      </div>
      {/* the switch of a replay stops only the replay, and somebody could take it for the real one */}
      {overview?.origin.source !== "replay" && <KillSwitch offered={!overview?.kill.engaged} />}
    </div>
  );
}

function Headline({ overview, old }: { overview: Overview; old: string }) {
  const { today, last_20, last_60, total, origin, account, now } = overview;
  const { currency } = origin;
  const replay = origin.source === "replay";
  // before the first reading of the account a zero would be a claim that nobody has made
  const begun = account !== null || today.trades > 0 || total.sessions > 0;
  return (
    <div className="headline">
      <div className={old}>
        <h2>{replay ? "Ostatni dzień" : `Dziś, ${day(today.day, Date.parse(now))}`}</h2>
        <p className="hero">
          <Money value={begun ? today.net + (today.open_profit ?? 0) : null} currency={currency} />
        </p>
        {begun ? (
          <p className="note">
            {replay && (
              <>
                {day(today.day, 0)}
                <br />
              </>
            )}
            zamknięte {result(today.net, null)}
            <br />
            {today.open_profit === null
              ? "bez otwartych pozycji, bo ich stan jest nieznany"
              : `otwarte ${result(today.open_profit, null)}`}
          </p>
        ) : (
          <p className="note">Wynik pojawi się, gdy program handlowy odczyta rachunek.</p>
        )}
      </div>
      <div>
        <h2>Średnio na sesję</h2>
        <p className="hero">
          <Money value={last_20.daily_mean} currency={currency} />
        </p>
        {last_20.sessions === 0 ? (
          <p className="note">Pierwsza średnia pojawi się po zakończeniu pierwszej sesji.</p>
        ) : (
          <p className="note">
            z ostatnich {plural(last_20.sessions, "sesji", "sesji", "sesji")}
            {last_60.sessions > last_20.sessions && (
              <>
                <br />z ostatnich {last_60.sessions}: {result(last_60.daily_mean, null)}
              </>
            )}
            {total.sessions > last_60.sessions && (
              <>
                <br />z wszystkich {count(total.sessions)}: {result(total.daily_mean, null)}
              </>
            )}
          </p>
        )}
      </div>
    </div>
  );
}

function OpenPositions() {
  const answer = useAnswer("/api/positions");
  const table = answer.data?.table;
  const title = table ? `Otwarte pozycje: ${table.rows.length}` : "Otwarte pozycje";
  return (
    <Section title={title} aside={table && <Age answer={answer} seen={table} />}>
      <Loaded answer={answer}>
        {({ table, origin, now }) =>
          table === null ? (
            <Empty>Nie wiadomo, czy coś jest otwarte: program handlowy jeszcze tego nie podał.</Empty>
          ) : table.rows.length === 0 ? (
            <Empty>Nic nie jest otwarte. Pozycja pojawi się tu, gdy strategia da sygnał, a bramka go przyjmie.</Empty>
          ) : (
            <div className={table.stale ? "old" : undefined}>
              <Table
                name="Otwarte pozycje"
                rows={table.rows}
                id={(p) => p.intent_id}
                columns={positionColumns(origin.currency)}
                details={(p) => <PositionDetails position={p} currency={origin.currency} now={Date.parse(now)} />}
              />
            </div>
          )
        }
      </Loaded>
    </Section>
  );
}

const positionColumns = (currency: string | null): Column<Schemas["Position"]>[] => [
  {
    head: "Rynek",
    cell: (p) => (
      <>
        <b>{words.market(p.market)}</b> {words.side(p.side)}
        {p.sl === null && (
          <span className="below">
            {" "}
            <Tag tone="bad">bez stop lossa</Tag>
          </span>
        )}
      </>
    ),
  },
  { head: "Loty", cell: (p) => lots(p.volume), figure: true, wide: true },
  { head: "Otwarcie", cell: (p) => price(p.entry, priceDigits(p.entry)), figure: true, wide: true },
  { head: "Teraz", cell: (p) => price(p.price, priceDigits(p.entry)), figure: true, wide: true },
  { head: "Stop loss", cell: (p) => price(p.sl, priceDigits(p.entry)), figure: true, wide: true },
  { head: "Wynik w\u00a0R", cell: (p) => <Money value={p.r} currency={null} />, figure: true },
  { head: inCurrency("Wynik", currency), cell: (p) => <Money value={p.profit} currency={null} />, figure: true },
];

interface PositionProps {
  position: Schemas["Position"];
  currency: string | null;
  now: number;
}

function PositionDetails({ position: p, currency, now }: PositionProps) {
  const digits = priceDigits(p.entry);
  return (
    <Facts
      rows={[
        ["Strategia", `${words.strategy(p.strategy_id)} (${p.strategy_id})`],
        ["Nazwa u brokera", p.symbol],
        ["Wielkość", `${lots(p.volume)} lota`],
        ["Cena otwarcia", price(p.entry, digits)],
        ["Cena teraz", price(p.price, digits)],
        ["Stop loss", p.sl === null ? <Tag tone="bad">nie ma</Tag> : price(p.sl, digits)],
        ["Cel zysku", p.tp === null ? "strategia go nie używa" : price(p.tp, digits)],
        ["Strata, gdy zadziała stop", amount(p.risk, currency)],
        ["Otwarta", `${moment(p.opened, now)}, ${ago((now - Date.parse(p.opened)) / 1000)}`],
        ["Zamknie się najpóźniej", moment(p.hold_until, now)],
        ["Numer w dzienniku", p.intent_id],
      ]}
    />
  );
}

/** Orders on their way. Most of the time there are none, and then there is nothing to show. */
function Unsettled() {
  const { data } = useAnswer("/api/positions");
  if (!data || data.unsettled.length === 0) return null;
  const now = Date.parse(data.now);
  return (
    <Section title="Zlecenia w drodze">
      <Table
        name="Zlecenia w drodze"
        rows={data.unsettled}
        id={(o) => o.intent_id}
        columns={[
          {
            head: "Rynek",
            cell: (o) => (
              <>
                <b>{words.market(o.market, o.symbol)}</b> {words.side(o.side)}
              </>
            ),
          },
          {
            head: "Stan",
            cell: (o) =>
              o.state === "UNKNOWN" ? <Tag tone="bad">{words.STATE.UNKNOWN}</Tag> : words.STATE[o.state],
          },
          { head: "Od", cell: (o) => span((now - Date.parse(o.updated)) / 1000), figure: true },
        ]}
        details={(o) => (
          <Facts
            rows={[
              o.state === "UNKNOWN" && ["Co to znaczy", "Broker nie potwierdził zlecenia. Dopóki to się nie wyjaśni, nic nowego się nie otworzy."],
              ["Odpowiedź brokera", o.message || "nie ma"],
              ["Strategia", `${words.strategy(o.strategy_id)} (${o.strategy_id})`],
              ["Nazwa u brokera", o.symbol],
              ["Wielkość", `${lots(o.volume)} lota`],
              ["Tryb", words.MODE[o.mode]],
              ["Ostatnia zmiana", moment(o.updated, now)],
              ["Numer w dzienniku", o.intent_id],
            ]}
          />
        )}
      />
    </Section>
  );
}

const RECENT_MS = 3 * 86_400_000;

function LatestAlerts() {
  const answer = useAnswer("/api/alerts");
  return (
    <Section title="Ostatnie alerty" aside={<a href="#/alerty">wszystkie</a>}>
      <Loaded answer={answer}>
        {({ rows, now }) => {
          // an alarm must not be pushed out by the warnings that came after it
          const recent = rows
            .filter((a) => Date.parse(now) - Date.parse(a.time) < RECENT_MS)
            .sort((a, b) => Number(b.severity === "critical") - Number(a.severity === "critical"))
            .slice(0, 3);
          if (recent.length === 0) return <Empty>W dzienniku nie ma ostrzeżeń z ostatnich 3 dni.</Empty>;
          return (
            <ul className="log">
              {recent.map((a) => (
                <li key={a.id}>
                  <Mark tone={a.severity === "critical" ? "bad" : "warn"} />
                  <span className="clamp">{words.alert(a)}</span>
                  <time className="note">{moment(a.time, Date.parse(now))}</time>
                </li>
              ))}
            </ul>
          );
        }}
      </Loaded>
    </Section>
  );
}

function LastSessions({ overview }: { overview: Overview }) {
  const answer = useAnswer("/api/daily", { sessions: 20 });
  return (
    <Section title={inCurrency("Ostatnie 20 sesji", overview.origin.currency)} aside={<a href="#/wyniki">wszystkie wyniki</a>}>
      <Loaded answer={answer}>
        {({ rows, origin, now }) =>
          rows.some((r) => r.trades > 0) ? (
            <DailyChart bars={rows.map((r) => ({ ...r, last: r.day }))} weeks={false} currency={origin.currency} now={Date.parse(now)} />
          ) : (
            <Empty>
              Nie ma jeszcze żadnej zamkniętej transakcji. Każda sesja dostanie tu swój słupek
              {overview.today.flat_by && `, obecna zamyka się o ${hour(overview.today.flat_by)}`}.
            </Empty>
          )
        }
      </Loaded>
    </Section>
  );
}

// -- limits, account, machinery ------------------------------------------------------------------

interface MeterProps {
  name: string;
  used: number;
  limit: number;
  text: (value: number) => string;
  /** Reaching this limit ends the trading, while the others only keep the next position away. */
  stops?: boolean;
}

/** How much of a limit is used. The words repeat what the colour says. */
function Meter({ name, used, limit, text, stops = false }: MeterProps) {
  const part = limit > 0 ? Math.min(Math.max(used / limit, 0), 1) : 0;
  const tone: Tone = stops && part === 1 ? "bad" : stops && part >= 0.8 ? "warn" : "idle";
  return (
    <div className={`meter ${tone}`}>
      <span>{name}</span>
      <span className="num">
        {tone !== "idle" && <Tag tone={tone}>{tone === "bad" ? "wykorzystane" : "blisko"}</Tag>} {text(Math.max(used, 0))} z{" "}
        {text(limit)}
      </span>
      <div className="track">
        <div style={{ width: `${part * 100}%` }} />
      </div>
    </div>
  );
}

function Limits({ overview, old }: { overview: Overview; old: string }) {
  const { risk, origin } = overview;
  const answer = useAnswer("/api/overview");
  const cash = money(null);
  return (
    <Section title="Limity ryzyka" aside={risk && <Age answer={answer} seen={risk} />}>
      {risk === null ? (
        <Empty>Limity pojawią się, gdy program handlowy odczyta rachunek.</Empty>
      ) : (
        <div className={old}>
          <p className="note">
            Kwoty{origin.currency && ` w ${origin.currency}`} na najgorszy przypadek: gdy zadziałają wszystkie stopy.
          </p>
          <Meter name="Strata dnia" used={risk.day_worst} limit={risk.day_limit} text={cash} stops />
          <Meter name="Spadek od szczytu" used={risk.drawdown_worst} limit={risk.drawdown_limit} text={cash} stops />
          <Meter name="Ryzyko otwartych pozycji" used={risk.open_risk} limit={risk.open_limit} text={cash} />
          <Meter name="Otwarte pozycje" used={risk.positions} limit={risk.positions_limit} text={count} />
          <Meter name="Transakcje w tej sesji" used={risk.trades_today} limit={risk.trades_limit} text={count} />
          <Facts
            rows={[
              ["Najwyżej na jedną transakcję", cash(risk.per_trade)],
              ["Kapitał na początku dnia", cash(risk.day_start)],
              ["Najwyższy kapitał", cash(risk.peak)],
              ["Blokada po stratach", commas(risk.halted) || "nie ma"],
            ]}
          />
        </div>
      )}
    </Section>
  );
}

function AccountAndTerminal({ overview, old }: { overview: Overview; old: string }) {
  const { account, gate, now } = overview;
  const answer = useAnswer("/api/overview");
  const cash = money(account?.currency ?? null);
  // a replay reports a terminal that is always in order, but there is none
  const terminal = overview.origin.source === "replay" ? null : overview.terminal;
  const yes = (ok: boolean, good: string, bad: string) => <Tag tone={ok ? "good" : "bad"}>{ok ? good : bad}</Tag>;
  return (
    <Section title={terminal ? "Rachunek i MetaTrader" : "Rachunek"} aside={account && <Age answer={answer} seen={account} />}>
      <div className={old}>
        {account === null ? (
          <Empty>Saldo pojawi się, gdy program handlowy odczyta rachunek.</Empty>
        ) : (
          <Facts
            rows={[
              ["Kapitał z otwartymi pozycjami", cash(account.equity)],
              ["Saldo bez otwartych pozycji", cash(account.balance)],
              ["Wolny depozyt", cash(account.margin_free)],
              ["Rachunek", words.SOURCE[account.source].name.toLowerCase()],
              account.source === "mt5" && ["Serwer i numer", `${account.server}, ${account.login}`],
              account.source === "mt5" && ["Sprawdzony jako demo", yes(account.is_demo, "tak", "NIE")],
              ["Pozycje na instrument", account.hedging ? "każda osobno" : "jedna wspólna"],
            ]}
          />
        )}
        {terminal && (
          <Facts
            rows={[
              ["MetaTrader i broker", yes(terminal.connected, "połączone", "brak połączenia")],
              ["Handel automatyczny", yes(terminal.trade_allowed, "włączony", "wyłączony")],
              ["Odpowiedź serwera brokera", `${count(terminal.ping_ms)} ms`],
              ["Wersja MetaTradera", String(terminal.build)],
            ]}
          />
        )}
        {gate && (
          <Facts
            rows={[
              ["Tryb", words.MODE[gate.mode]],
              ["Nowe pozycje", gate.open ? <Tag tone="good">dozwolone</Tag> : <Tag tone="warn">wstrzymane</Tag>],
              gate.blocked_by.length > 0 && ["Dlaczego", commas(gate.blocked_by.join("; "))],
              ["Stan z", moment(gate.as_of, Date.parse(now), { seconds: true })],
            ]}
          />
        )}
      </div>
    </Section>
  );
}

function Machinery({ overview }: { overview: Overview }) {
  const answer = useAnswer("/api/overview");
  const passed = useAge(answer) ?? 0;
  return (
    <Section title="Programy">
      <ul className="log">
        {overview.processes.map((p) => {
          const started = p.age_seconds !== null;
          const tone = !p.alive || p.status === "error" ? "bad" : p.status === "degraded" ? "warn" : "good";
          const state = !started ? "jeszcze się nie zgłosił" : !p.alive ? "milczy" : words.PROCESS[p.status ?? "ok"];
          return (
            <li key={p.name}>
              <Mark tone={tone} />
              <span>
                {p.label}: {state}
                {p.detail && <span className="note clamp">{p.detail}</span>}
              </span>
              <span className="note" title={p.pid === null ? undefined : `numer procesu ${p.pid}`}>
                {started && ago(p.age_seconds! + passed)}
              </span>
            </li>
          );
        })}
      </ul>
    </Section>
  );
}
