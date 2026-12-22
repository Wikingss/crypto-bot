import { expect, test } from "vitest";
import { NEVER, cutOff, overview, process, seen, silent } from "./test/samples";
import { LOST_AFTER, changing, closing, judge, trusted } from "./verdict";

const fresh = { age: 2, failure: null };
const plain = (text: string) => text.replaceAll("\u00a0", " ");
const said = (...of: Parameters<typeof judge>) => {
  const { tone, title, reasons } = judge(...of);
  return { tone, title, text: plain(reasons.join(" ")) };
};

test("a healthy desk works, whatever the market does", () => {
  expect(said(overview(), fresh)).toMatchObject({ tone: "good", title: "Działa" });
  const { today } = overview();
  const weekend = overview({ today: { ...today, session: false, market_open: false, flat_by: null } });
  expect(said(weekend, fresh)).toMatchObject({ tone: "good", title: "Działa" });
  expect(said(weekend, fresh).text).toContain("Rynek jest zamknięty");
  // positions are closed before the end of the day, and nothing new is opened after that
  const evening = overview({ now: "2027-01-05T21:56:00Z" });
  expect(said(evening, fresh).text).toContain("Na dziś koniec");
});

test("without any answer nothing is claimed", () => {
  expect(said(null, { age: null, failure: null })).toMatchObject({ tone: "idle" });
  const broken = said(null, { age: null, failure: "Serwer nie odpowiada." });
  expect(broken.tone).toBe("bad");
  expect(broken.text).toContain("Serwer nie odpowiada.");
});

test("one lost question is no alarm, a lost connection is", () => {
  const failure = "Serwer nie odpowiada.";
  expect(said(overview(), { age: LOST_AFTER - 1, failure }).tone).toBe("good");
  const lost = said(overview(), { age: 180, failure });
  expect(lost.tone).toBe("bad");
  expect(lost.text).toContain("3 min temu");
  // the phone was asleep: the numbers are old, but nobody has failed yet
  expect(said(overview(), { age: 7200, failure: null }).tone).toBe("idle");
});

test("a silent trader outweighs everything that its old data say", () => {
  const { tone, title, text } = said(silent(600), fresh);
  expect(tone).toBe("bad");
  expect(title).toBe("Program handlowy milczy");
  expect(text).toContain("Ostatnio odezwał się 10 min temu.");
  // the stops of a real demo account lie at the broker, a simulated position has nobody else
  expect(text).not.toContain("u brokera");
  const { account, risk } = silent(600);
  const demo = overview({ ...silent(600), account: { ...account!, source: "mt5" } });
  expect(said(demo, fresh).text).toContain("stop lossy u brokera");
  // and nobody has to hurry to the broker when there was nothing to look after
  expect(said({ ...demo, risk: { ...risk!, positions: 0 } }, fresh).text).toContain("nic nie było otwarte");
});

test("a silence that the supervisor could not end sends somebody to the server", () => {
  expect(said(silent(300), fresh).text).toContain("Jeśli to potrwa dłużej niż 10 minut");
  const { text } = said(silent(3 * 3600), fresh);
  expect(text).toContain("Zajrzyj na serwer");
  expect(text).not.toContain("10 minut");
});

test("several silent processes are named in one sentence", () => {
  const many = overview({
    processes: [
      process("trader", NEVER),
      process("collector", NEVER),
      process("agents", { alive: false, age_seconds: 900 }),
      process("api"),
      process("supervisor", NEVER),
    ],
  });
  const { text } = said(many, fresh);
  expect(text).toContain("Nie działają też: zbieranie notowań, agenci AI, nadzorca.");
  expect(text).not.toContain("Nadzorca sam");
});

test("a trader that never started is not called silent", () => {
  const fresher = overview({
    gate: null,
    account: null,
    risk: null,
    terminal: null,
    processes: [process("trader", NEVER), process("api")],
    problems: ["Proces „handel” jeszcze się nie zgłosił."],
  });
  expect(said(fresher, fresh)).toMatchObject({ tone: "bad", title: "Program handlowy jeszcze nie ruszył" });
});

test("old data of a living trader are an alarm, a missing helper is a warning", () => {
  const { account } = overview();
  const old = overview({
    account: { ...account!, ...seen(200) },
    problems: ["Dane „rachunek” są sprzed 3 min."],
  });
  expect(said(old, fresh)).toMatchObject({
    tone: "bad",
    title: "Brakuje świeżych danych",
    text: "Dane „rachunek” są sprzed 3 min.",
  });
  // quotes are not part of this answer, the sentence is all there is
  expect(said(overview({ problems: ["Dane „notowania” są sprzed 3 min."] }), fresh).tone).toBe("bad");
  const helper = overview({
    processes: [process("trader"), process("agents", { alive: false, age_seconds: 900 })],
    problems: ["Proces „agenci AI” milczy od 15 min."],
  });
  expect(said(helper, fresh)).toMatchObject({ tone: "warn", title: "Działa, ale nie wszystko" });
});

test("a broker that cannot be reached is named, with the reason and with what guards the positions", () => {
  const { tone, title, text } = said(cutOff(1500), fresh);
  expect([tone, title]).toEqual(["bad", "Brak łączności z brokerem"]);
  expect(text).toMatch(/^Terminal nie ma polaczenia z serwerem brokera\. Otwartych pozycji pilnują teraz/);
  expect(text).toContain("Liczby na tej stronie są sprzed 25 min.");
  // one cause, told once
  expect(text).not.toMatch(/Dane „|działa częściowo|Nie otwiera nowych pozycji/);
  // the trader tries again and again: while it does, the terminal's last word may be older than a minute
  const { terminal, processes } = cutOff(1500);
  const trying = cutOff(1500, {
    terminal: { ...terminal!, ...seen(90) },
    processes: processes.map((p) => (p.name === "trader" ? { ...p, status: "busy", detail: "laczenie" } : p)),
  });
  expect(said(trying, fresh).title).toBe("Brak łączności z brokerem");
});

test("a lost broker is an alarm only when it lasts and when it matters", () => {
  expect(said(cutOff(20), fresh)).toMatchObject({ tone: "warn", title: "Brak łączności z brokerem" });
  const { risk, today } = cutOff(1500);
  const idle = { ...risk!, positions: 0 };
  const closed = { ...today, session: false, market_open: false };
  expect(said(cutOff(1500, { risk: idle }), fresh).tone).toBe("bad");
  const weekend = said(cutOff(1500, { risk: idle, today: closed }), fresh);
  expect(weekend.tone).toBe("warn");
  expect(weekend.text).toContain("Rynek jest teraz zamknięty");
  expect(said(cutOff(1500, { today: closed }), fresh).tone).toBe("bad");
});

test("a trader that is only starting is no alarm", () => {
  const names = ["rachunek", "MetaTrader", "bramka zleceń", "limity ryzyka", "pozycje", "notowania"];
  const busy = [process("trader", { status: "busy", detail: "laczenie z terminalem" }), process("api")];
  const problems = names.map((n) => `Program handlowy nie podał danych: ${n}.`);
  const nothing = { account: null, terminal: null, gate: null, risk: null } as const;
  expect(said(overview({ ...nothing, processes: busy, problems }), fresh)).toEqual({
    tone: "warn",
    title: "Program handlowy startuje",
    text: "Laczenie z terminalem. Pierwsze liczby pojawią się, gdy odczyta rachunek.",
  });
  // started again: the numbers of the time before are still there, and old
  const { account } = overview();
  const again = overview({
    account: { ...account!, ...seen(200) },
    processes: busy,
    problems: ["Dane „rachunek” są sprzed 3 min."],
  });
  const { tone, title, text } = said(again, fresh);
  expect([tone, title]).toEqual(["warn", "Program handlowy jest zajęty"]);
  expect(text).toContain("Liczby na tej stronie są sprzed 3 min.");
  // busy with an order for a second or two is everyday work
  expect(said(overview({ processes: busy }), fresh).tone).toBe("good");
});

test("a part of the desk that works only partly is told, the optional agents are not", () => {
  const half = (name: "trader" | "agents") =>
    overview({
      processes: [process("trader"), process("agents")].map((p) =>
        p.name === name ? { ...p, status: "degraded", detail: "XAUUSD: za malo historii" } : p,
      ),
    });
  expect(said(half("trader"), fresh)).toEqual({
    tone: "warn",
    title: "Działa, ale nie wszystko",
    text: "Proces „handel” działa częściowo: XAUUSD: za malo historii.",
  });
  expect(said(half("agents"), fresh).tone).toBe("good");
});

test("an account at the broker that is not a demo account is an alarm", () => {
  const { account } = overview();
  const wrong = overview({
    account: { ...account!, source: "mt5", is_demo: false },
    problems: ["To nie demo."],
  });
  expect(said(wrong, fresh)).toMatchObject({
    tone: "bad",
    title: "To nie jest rachunek demo",
    text: "To nie demo.",
  });
  // a simulated account is nobody's account, so the question does not arise
  expect(said(overview({ account: { ...account!, is_demo: false } }), fresh).tone).toBe("good");
});

test("an engaged kill switch says who, when, why and how to go on", () => {
  const kill = { engaged: true, reason: "dziwne spready", since: "2027-01-05T14:12:00Z", actor: "panel" };
  const { tone, title, text } = said(overview({ kill }), fresh);
  expect([tone, title]).toEqual(["bad", "Zatrzymane wyłącznikiem"]);
  for (const part of ["dziwne spready", "15:12", "panel", "desk unkill --reason"])
    expect(text).toContain(part);
  // stopped by the file alone: nobody knows when or by whom
  const bare = said(overview({ kill: { engaged: true, reason: null, since: null, actor: null } }), fresh);
  expect(bare.text).not.toMatch(/null|undefined|Invalid/);
});

test("after a stop the panel says whether something is still open", () => {
  const kill = { engaged: true, reason: "x", since: null, actor: null };
  const { risk } = overview();
  const left = (positions: number, age = 3) =>
    said(overview({ kill, risk: { ...risk!, ...seen(age), positions } }), fresh).text;
  expect(left(2)).toContain("Jeszcze do zamknięcia: 2.");
  expect(left(0)).toContain("Nic nie jest już otwarte.");
  expect(left(2, 200)).not.toMatch(/do zamknięcia|już otwarte/);
});

test("nobody promises to close positions who cannot do it", () => {
  expect(closing(overview(), 2)).toBe("Otwarte pozycje od razu zamknie program handlowy.");
  const { account } = silent(600);
  const demo = { ...silent(600), account: { ...account!, source: "mt5" } } as const;
  expect(plain(closing(demo, 2))).toMatch(/nie zamknie, bo nie działa.*w aplikacji MetaTrader 5/);
  expect(plain(closing(cutOff(1500), 2))).toMatch(
    /nie zamknie, bo nie ma łączności z brokerem.*MetaTrader 5/,
  );
  // a simulated position exists in no terminal
  expect(closing(silent(600), 2)).not.toContain("MetaTrader");
  // from here nobody can see whether the trader works
  for (const text of [closing(null, null), closing(overview(), LOST_AFTER + 1)])
    expect(text).toContain("jeśli działa");
});

test("an alarm that was known does not vanish with the connection", () => {
  const kill = { engaged: true, reason: "dziwne spready", since: "2027-01-05T14:12:00Z", actor: "panel" };
  const lost = said(overview({ kill }), { age: 180, failure: "Serwer nie odpowiada." });
  expect(lost.title).toBe("Brak połączenia z systemem");
  expect(lost.text).toContain("Stan z tamtej chwili: zatrzymane wyłącznikiem.");
  // nothing was wrong then, and nobody knows whether that is still so
  expect(said(overview(), { age: 180, failure: "Serwer nie odpowiada." }).text).not.toContain(
    "Stan z tamtej chwili",
  );
});

test("a halt of the risk manager waits for a person", () => {
  const { risk } = overview();
  const { tone, text } = said(
    overview({ risk: { ...risk!, halted: "obsuniecie 101.20, limit 10.0%" } }),
    fresh,
  );
  expect(tone).toBe("bad");
  expect(text).toContain("obsuniecie 101.20, limit 10.0%");
  expect(text).toContain("desk resume --reason");
});

test("a closed gate is a warning with its reasons", () => {
  const { gate } = overview();
  const shut = overview({
    gate: { ...gate!, open: false, blocked_by: ["terminal nie ma polaczenia z brokerem"] },
  });
  const text = "Terminal nie ma polaczenia z brokerem.";
  expect(said(shut, fresh)).toEqual({ tone: "warn", title: "Nie otwiera nowych pozycji", text });
});

test("a day that ended at its limit of loss needs nobody, and the panel says so", () => {
  const { gate, risk } = overview();
  const over = "strata dnia 21.30 przekroczyla dzienny limit 20.00";
  const shut = (blocked_by: string[], changes: Partial<NonNullable<typeof risk>> = {}) =>
    said(
      overview({
        gate: { ...gate!, open: false, blocked_by },
        risk: { ...risk!, positions: 0, open_risk: 0, day_worst: 21.3, day_limit: 20, over, ...changes },
      }),
      fresh,
    );
  expect(shut([over])).toEqual({
    tone: "warn",
    title: "Nie otwiera nowych pozycji",
    text: `S${over.slice(1)}. Na dziś koniec, w następnej sesji program sam zacznie znowu.`,
  });
  // the last position was closed a little better than its stop, or somebody paid money in afterwards
  expect(shut([over], { day_worst: 19.2 }).text).toContain("sam zacznie");
  // another reason may outlast the day, and a halt certainly does
  expect(shut([over, "kalendarz jest pusty"]).text).not.toContain("sam zacznie");
  const halted = "obsuniecie 101.20, limit 10.0%";
  expect(shut([halted, over], { halted }).text).not.toContain("sam zacznie");
  // the stops of open positions could cost more than the day allows, but the gate is shut for another reason
  expect(shut(["kalendarz jest pusty"], { over: "" }).text).toBe("Kalendarz jest pusty.");
});

test("what else is wrong keeps its name", () => {
  const { gate } = overview();
  const both = overview({
    processes: [process("trader"), process("agents", { alive: false, age_seconds: 108_000 })],
    problems: ["Proces „agenci AI” milczy od 30 godz.."],
    gate: { ...gate!, open: false, blocked_by: ["kalendarz jest pusty. "] },
  });
  expect(said(both, fresh)).toEqual({
    tone: "warn",
    title: "Działa, ale nie wszystko",
    text: "Proces „agenci AI” milczy od 30 godz. Nie otwiera nowych pozycji. Kalendarz jest pusty.",
  });
});

test("a mode that the trader has not taken over yet is told", () => {
  const changed = overview({ origin: { mode: "DEMO", source: "mt5", currency: "USD" } });
  expect(said(changed, fresh)).toMatchObject({ tone: "warn" });
  expect(said(changed, fresh).text).toBe(
    "Najpierw zamknie to, co jest jeszcze otwarte w trybie symulacji. Do tego czasu nie otworzy nic nowego.",
  );
});

test("the account of the mode before is not taken for that of the new one", () => {
  expect(changing(overview())).toBe(false);
  expect(changing(overview({ account: null }))).toBe(false);
  expect(changing(overview({ origin: { mode: "DEMO", source: "mt5", currency: null } }))).toBe(true);
});

test("a replay is not a silent desk but an old story", () => {
  const replay = {
    ...silent(86_400 * 30),
    origin: { mode: "DRY_RUN", source: "replay", currency: "USD" },
  } as const;
  const { tone, title, text } = said({ ...replay, now: "2026-11-03T09:59:01Z" }, fresh);
  expect([tone, title]).toEqual(["idle", "Odtwarzanie historii"]);
  // the signs of life of a replay carry its own old time, so nobody can tell whether it is still running
  expect(text).toContain("Zapis sięga do 3 lis 2026, 10:59.");
  expect(text).not.toMatch(/milczy|skończyło|trwa/);
});

test("numbers of the trader are trusted only while it lives and speaks", () => {
  expect(trusted(overview(), 2)).toBe(true);
  expect(trusted(null, null)).toBe(false);
  expect(trusted(silent(600), 2)).toBe(false);
  expect(trusted(overview(), LOST_AFTER + 1)).toBe(false);
  const { account } = overview();
  expect(trusted(overview({ account: { ...account!, ...seen(200) } }), 2)).toBe(false);
  // a view that is fresh stays so while others grow old
  const lost = cutOff(1500);
  expect(trusted(lost, 2)).toBe(false);
  expect(trusted(lost, 2, [lost.terminal])).toBe(true);
  expect(trusted(lost, 2, [lost.account])).toBe(false);
});
