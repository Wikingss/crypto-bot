/**
 * Uses the built panel in a real browser the way its owner does, and takes pictures on the way.
 *
 *     node tests/dashboard/flows.cjs FOLDER [scene ...]
 *
 * Like look.cjs it needs a global Playwright and is started by hand. All scenes take about two minutes.
 */
const assert = require("node:assert/strict");
const { mkdirSync } = require("node:fs");
const { join } = require("node:path");
const { chromium } = require("playwright");
const { SCREENS, open, serve } = require("./look.cjs");

const [folder, ...wanted] = process.argv.slice(2);

/** Every list unfolds, every chart answers to a finger and to the arrow keys. */
async function details({ page, server: { url }, shot, clean }) {
  for (const [name, row] of [["", 0], ["wyniki", 0], ["decyzje", 0], ["rynki", 0], ["strategie", 0], ["alerty", 0]]) {
    await page.goto(`${url}#/${name}`);
    await page.locator(".unfold").nth(row).click();
    await page.locator(".details").first().waitFor();
    await shot(`details-${name || "teraz"}`, page.locator(".details").first());
  }
  await page.goto(`${url}#/wyniki`);
  const chart = page.locator(".plot").first();
  await chart.scrollIntoViewIfNeeded();
  await chart.focus();
  await page.keyboard.press("End");
  assert.match(await chart.locator(".tip").innerText(), /jeszcze trwa/);
  await shot("tip-keys");
  const box = await page.locator(".plot").nth(1).boundingBox();
  await page.mouse.move(box.x + box.width * 0.4, box.y + 60);
  await shot("tip-mouse");
  await page.locator("summary").first().click();
  await page.getByRole("table", { name: "Wynik każdej sesji" }).waitFor();
  const trades = page.getByRole("table", { name: "Zamknięte transakcje, od najnowszej" }).locator(".unfold");
  const newest = await trades.count();
  await page.getByRole("button", { name: "Pokaż starsze" }).click();
  await trades.nth(newest).waitFor();
  // a desk with a few months behind it has no need for weeks, whatever period is chosen
  await page.getByRole("button", { name: "dwa lata" }).click();
  await settled(page);
  assert.deepEqual(await daily(page), { title: "Wynik każdej sesji", averages: 2 });
  clean();
}

/** Red is kept for what needs a person, and a day that ended at its limit of loss needs nobody. */
async function calm({ page, server: { url }, clean }) {
  await page.goto(url);
  const limit = page.locator(".meter", { hasText: "Strata dnia" });
  assert.match(await limit.innerText(), /wykorzystane/);
  assert.equal(await page.locator(".bad").count(), 0);
  clean();
}

/** Everything has arrived. An empty page is not ready either, only younger. */
const settled = (page) =>
  page.waitForFunction(() => /\S/.test(document.body.innerText) && !document.body.innerText.includes("Wczytuję"));
const daily = (page) =>
  page.evaluate(() => {
    const section = document.querySelector("section:has(.plot)");
    return { title: section.querySelector("h2").innerText, averages: section.querySelectorAll(".line").length };
  });

/** Two years of trading are drawn in weeks, sixty sessions one by one. */
async function periods({ page, server: { url }, shot, clean }) {
  await page.goto(`${url}#/wyniki`);
  for (const [period, title, averages] of [["dwa lata", "Wynik każdego tygodnia", 0], ["60 sesji", "Wynik każdej sesji", 2]]) {
    await page.getByRole("button", { name: period }).click();
    await page.getByRole("heading", { name: title }).waitFor();
    assert.deepEqual(await daily(page), { title, averages });
    await shot(`period-${averages}`);
  }
  clean();
}

/** What a record lacks is called unknown: "none" would be a claim, and so would a loss that no stop limits. */
async function gaps({ page, server: { url }, clean }) {
  const unfolded = async (name, row) => {
    await page.goto(`${url}#/${name}`);
    await page.getByRole("button", { name: row }).first().click();
    return (await page.locator(".details").first().innerText()).replaceAll("\u00a0", " ");
  };
  assert.match(await unfolded("", /bez stop lossa/), /Strata, gdy zadziała stop\s+bez granicy/);
  assert.match(await unfolded("decyzje", "16:06"), /Policzona wielkość\s+nieznana\s+Ryzyko\s+nieznane/);
  clean();
}

/** On the day when the mode is changed the results of every strategy begin anew. The old ones must not be gone. */
async function before({ page, server: { url }, clean }) {
  await page.goto(`${url}#/strategie`);
  await page.getByText("Wyniki w symulacji").click();
  const table = page.getByRole("table", { name: "Wyniki strategii: symulacja" });
  await table.locator(".unfold").first().click();
  assert.match(await table.locator(".details").first().innerText(), /Ostatnia transakcja/);
  clean();
}

/** The scan judges markets, but only the gate judges orders: nobody may take its "no" for a protection. */
async function harmless({ page, server: { url }, clean }) {
  await page.goto(`${url}#/rynki`);
  const scan = page.locator("section", { has: page.getByRole("heading", { name: "Przegląd rynków" }) });
  await scan.locator(".unfold").first().click();
  await scan.locator(".details").waitFor();
  const said = (await scan.innerText()).replaceAll("\u00a0", " ").replaceAll("\n", " ");
  assert.match(said, /„Nie” niczego nie blokuje: o każdym zleceniu rozstrzyga bramka/);
  assert.match(said, /Rynek teraz [\p{L} ]+; to sam opis, niczego nie otwiera ani nie blokuje/u);
  clean();
}

/** What an agent wrote before its latest report is asked for only when somebody wants to read it. */
async function earlier({ page, server: { url }, shot, clean }) {
  const asked = [];
  page.on("request", (r) => r.url().includes("/api/reports") && asked.push(new URL(r.url()).search));
  await page.goto(`${url}#/ai`);
  await settled(page);
  const by = (name) => page.locator("section", { has: page.getByRole("heading", { name }) });
  await by("Pomysły").getByText("Źródła i cały zapis").click();
  assert.deepEqual(asked, []);
  await by("Audyt").getByText("Poprzednie raporty").click();
  const reports = by("Audyt").locator("summary", { hasText: "koszt" });
  await reports.first().click();
  assert.match(await reports.first().innerText(), /^Sesja czw\.\s31\sgru\s2026, koszt 0,\d{3}\sUSD$/);
  await by("Audyt").getByText("Zwykła sesja, bez błędów w zleceniach.").nth(1).waitFor();
  await shot("earlier", by("Audyt"));
  await by("Wiadomości").getByText("Poprzednie raporty").click();
  await by("Wiadomości").getByText("Ten agent nie napisał jeszcze innego raportu.").waitFor();
  assert.deepEqual(asked, ["?role=auditor", "?role=researcher"]);
  clean();
}

const REASON = "Sprawdzam, czy wyłącznik działa";
const REFUSED = {
  status: 503,
  json: { now: "2027-01-05T15:07:12Z", error: "Wyłącznik NIE zadziałał: dysk jest pełny" },
};

/** The dialog of the kill switch, as a person finds it. */
const dialog = (page) => {
  const button = (name) => page.getByRole("button", { name });
  const ready = () => page.locator("dialog[open] .actions:not(.waiting)").waitFor();
  return {
    stop: button("Zatrzymaj handel"),
    reason: page.getByLabel("Własnymi słowami"),
    next: button("Dalej"),
    yes: button("Tak, zatrzymaj"),
    again: button("Spróbuj jeszcze raz"),
    close: button("Zamknij"),
    ready,
    /** The buttons of each step take no notice of a click that comes too early. */
    press: async (target) => {
      await ready();
      await target.click();
    },
    says: (title) => page.locator("dialog[open]").getByRole("heading", { name: title }).waitFor(),
  };
};

/** The second half of a double click hits no button of the next step, wherever that one comes to lie. */
async function doubleClicks({ page, server: { url }, clean }) {
  const { stop, reason, next, yes, close, ready, press, says } = dialog(page);
  let asked = 0;
  await page.route("**/api/kill", (route) => (asked++, route.fulfill(REFUSED)));
  await page.goto(url);
  const twice = async (button) => {
    await ready();
    const { x, y, width, height } = await button.boundingBox();
    await page.mouse.dblclick(x + width / 2, y + height / 2);
  };
  // on this screen the buttons of two steps lie on each other for reasons of these lengths
  for (const length of [20, 200]) {
    await stop.click();
    await reason.fill("ab ".repeat(length / 3));
    const before = asked;
    await twice(next);
    await says("Na pewno zatrzymać?");
    await ready();
    assert.equal(asked, before, "a double click must not stop the desk");
    await twice(yes);
    await page.waitForTimeout(500);
    await says("Handel NIE jest zatrzymany");
    await press(close);
  }
  await page.unroute("**/api/kill");
  clean(/status of 503/);
}

/** An emergency without a mouse: however fast the keys are, none of them is lost and the dialog keeps the focus. */
async function keys({ page, server: { url }, clean }) {
  const { stop, says } = dialog(page);
  await page.route("**/api/kill", (route) => route.fulfill(REFUSED), { times: 1 });
  await page.goto(url);
  const type = async (...names) => {
    for (const name of names) await page.keyboard.press(name);
  };
  await stop.focus();
  await type("Enter");
  await says("Dlaczego zatrzymujesz handel?");
  await type("Tab", "Space", "Tab", "Tab", "Tab", "Tab", "Tab", "Enter");
  await says("Na pewno zatrzymać?");
  await type("Tab", "Tab", "Enter");
  await says("Handel NIE jest zatrzymany");
  await type("Tab", "Tab", "Enter");
  assert.equal(await page.locator("dialog[open]").count(), 0);
  clean(/status of 503/);
}

/** Whoever leaves while the answer is on its way gets to know all the same that nothing was stopped. */
async function impatience({ page, server: { url }, clean }) {
  const { stop, reason, next, yes, close, press, says } = dialog(page);
  await page.goto(`${url}#/alerty`);
  const back = () => page.goBack();
  const escape = async () => {
    // a browser gives in at the third time
    for (let i = 0; i < 3; i++) await page.keyboard.press("Escape");
  };
  for (const leave of [back, escape]) {
    await page.getByRole("link", { name: "Teraz" }).click();
    await page.route(
      "**/api/kill",
      async (route) => {
        await new Promise((done) => setTimeout(done, 1000));
        await route.fulfill(REFUSED);
      },
      { times: 1 },
    );
    await stop.click();
    await reason.fill(REASON);
    await press(next);
    await press(yes);
    await says("Zatrzymuję…");
    await leave();
    await says("Handel NIE jest zatrzymany");
    await press(close);
  }
  clean(/status of 503/);
}

/** Two deliberate steps stop the trading, and one of them can be taken back. */
async function kill({ page, server: { url }, shot, clean }) {
  const { stop, reason, next, yes, again, close, ready, press, says } = dialog(page);
  await page.goto(url);
  await stop.click();
  await ready();
  await shot("kill-reason");
  assert.ok(await next.isDisabled(), "a reason is needed");
  // by hand, because the panel draws itself anew every second meanwhile
  await reason.click();
  await page.keyboard.type(REASON, { delay: 90 });
  assert.equal(await reason.inputValue(), REASON);
  await press(next);
  await ready();
  await shot("kill-confirm");
  await page.keyboard.press("Escape");
  assert.ok(await stop.isVisible(), "nothing was stopped");

  await stop.click();
  await reason.fill(REASON);
  await press(next);
  // whatever goes wrong is told, never hidden, and leads back to the same question
  const answers = [
    ["Handel NIE jest zatrzymany", REFUSED],
    ["Nie wiadomo, czy zadziałało", { status: 502, body: "Bad gateway" }],
  ];
  for (const [title, answer] of answers) {
    await page.route("**/api/kill", (route) => route.fulfill(answer), { times: 1 });
    await press(yes);
    await says(title);
    await ready();
    await shot(`kill-${answer.status}`);
    await press(again);
  }
  await press(yes);
  await says("Handel zatrzymany");
  await ready();
  await shot("kill-done");
  await press(close);
  await page.getByRole("heading", { name: "Zatrzymane wyłącznikiem" }).waitFor();
  assert.match(await page.locator(".state").innerText(), /Sprawdzam, czy wyłącznik działa/);
  clean(/status of 50[23]/);
}

/** The server disappears: old numbers turn grey and every page says so, until it is back. */
async function lost({ page, server, shot }) {
  await page.goto(server.url);
  await page.getByRole("heading", { name: "Zatrzymane wyłącznikiem" }).waitFor();
  server.stop();
  await page.getByRole("heading", { name: "Brak połączenia z systemem" }).waitFor({ timeout: 40_000 });
  assert.match(await page.locator(".state").innerText(), /Stan z tamtej chwili: zatrzymane wyłącznikiem\./);
  await shot("lost");
  await page.getByRole("link", { name: "Rynki" }).click();
  assert.equal(await page.locator("main.lost").count(), 1);
  assert.match(await page.locator(".pulse").innerText(), /Brak połączenia z systemem/);

  const again = await serve("normal", server.port);
  try {
    // nobody reloads the page of a monitor on the wall
    await page.locator(".pulse", { hasText: "dane sprzed" }).waitFor({ timeout: 20_000 });
    assert.equal(await page.locator("main.lost").count(), 0);
    // also what is asked for only once a minute is there again at once
    await page.waitForFunction(() => !document.querySelector(".failure"), null, { timeout: 10_000 });
  } finally {
    again.stop();
  }
}

/** An update restarts the server. The page of a monitor on the wall then loads the new panel, and only then. */
async function updated({ page, server: { url }, clean }) {
  const { stop, reason } = dialog(page);
  await page.clock.install();
  await page.goto(url);
  await settled(page);
  await page.evaluate(() => (window.old = true));
  const same = () => page.evaluate(() => window.old === true);
  const restart = async (change) => {
    await page.route("**/api/**", (route) => route.abort());
    await page.clock.runFor(20_000);
    await page.getByRole("heading", { name: "Brak połączenia z systemem" }).waitFor();
    await page.unroute("**/api/**");
    const asked = page.waitForResponse(url);
    await page.route(
      url,
      async (route) => {
        const response = await route.fetch();
        await route.fulfill({ response, body: change(await response.text()) });
      },
      { times: 1 },
    );
    await page.clock.runFor(6_000);
    await (await asked).finished();
    await page.waitForTimeout(300);
  };
  const newer = (html) => html.replace(/index-[\w-]+\.js/, "index-newer.js");

  await restart((html) => html);
  assert.ok(await same(), "nothing has changed, so nobody may lose the place");
  await restart(() => "<title>Log in to the network of the hotel</title>");
  assert.ok(await same(), "this is no panel at all");
  await stop.click();
  await reason.fill(REASON);
  await restart(newer);
  assert.equal(await reason.inputValue(), REASON, "whoever stops the trading is not interrupted");
  await page.keyboard.press("Escape");
  await restart(newer);
  assert.equal(await same(), false, "the old panel must not read the answers of a new program");
  clean(/ERR_FAILED/);
}

/** What a page has to say in states that are easy to get wrong, and what it must not say. */
const says = (name, ...texts) =>
  async function reading({ page, server: { url }, clean }) {
    await page.goto(`${url}#/${name}`);
    await settled(page);
    const said = (await page.locator("body").innerText()).replaceAll("\u00a0", " ").replaceAll("\u2060", "");
    for (const text of texts)
      if (text instanceof RegExp) assert.doesNotMatch(said, text);
      else assert.ok(said.includes(text), `"${text}" is missing in\n${said}`);
    clean();
  };

/** What is done in each scene, in this order: the last step of the normal day takes the server away. */
const FLOWS = {
  extreme: [
    periods,
    gaps,
    // the reason why an agent has failed stands next to the news that it has
    says("ai", "nie udało się 31 godz. temu", "przekroczony czas oczekiwania na model: 3 proby, koszt 0,120 USD"),
  ],
  normal: [
    details,
    // what the strategies in use would do to an account: in good years and in bad ones, never in one kind alone
    says("strategie", "Kwoty w USD", "Jak w 2010–2023", "Jak w 2024–2026"),
    harmless,
    earlier,
    // the titles as `desk.alerts` writes them
    says("alerty", "wszystkie alarmy („Trading desk: ALARM”)", "najważniejsze ostrzeżenia („Trading desk”)"),
    doubleClicks,
    keys,
    impatience,
    kill,
    lost,
  ],
  // the terminal has lost its broker: the reason comes first, and nothing is claimed that nobody measured
  cut_off: [
    says(
      "",
      "Brak łączności z brokerem",
      "Otwartych pozycji pilnują teraz tylko stop lossy u brokera",
      "Liczby na tej stronie są sprzed 25 min",
      /Wersja MetaTradera\s+0/,
      /\b0 ms/,
    ),
  ],
  starting: [says("", "Program handlowy startuje", /Brakuje świeżych danych/)],
  lost_day: [says("", "w następnej sesji program sam zacznie znowu", "Blokada do zdjęcia na serwerze", /Blokada po stratach/), calm],
  evening: [says("", "Nowa sesja, śr. 6 sty", "poprzednia sesja, wt. 5 sty: ", /Dziś/), updated],
  // the switch would stop only the replay, and nothing will open any more in one that has ended
  replay: [
    says("", "ODTWARZANIE HISTORII", "Nic nie jest otwarte.", /Zatrzymaj handel/, /Pozycja pojawi się/),
    says("ai", "W odtwarzaniu historii ta część systemu nie pracuje.", /jeszcze nie pracował/),
  ],
  // what belongs to one account stands under the name of no other
  to_demo: [
    says(
      "",
      "ZMIANA TRYBU",
      "Wynik pojawi się po zmianie trybu.",
      "To jeszcze pozycje poprzedniego trybu: symulacja.",
      "Wynik w USD",
      /RACHUNEK DEMO/,
    ),
    says("decyzje", "Sesja pon. 4 sty, symulacja"),
    before,
  ],
  from_demo: [
    says("", "ZMIANA TRYBU", "To jeszcze pozycje poprzedniego trybu: rachunek demo.", "Wynik w USD", /SYMULACJA/),
    says("decyzje", "Sesja pon. 4 sty, rachunek demo"),
  ],
};

/** A server with one scene, and a phone that looks at it. */
async function visit(browser, scene) {
  const server = await serve(scene);
  try {
    const { page, complaints, close } = await open(browser, server.url, { viewport: SCREENS.phone, hasTouch: true });
    const shot = (name, part = page) => part.screenshot({ path: join(folder, `flow-${name}.png`) });
    const clean = (expected) => assert.deepEqual(complaints.filter((text) => !expected?.test(text)), []);
    for (const flow of FLOWS[scene]) {
      await flow({ page, server, shot, clean });
      complaints.length = 0;
    }
    await close();
  } finally {
    server.stop();
  }
}

async function main() {
  mkdirSync(folder, { recursive: true });
  const browser = await chromium.launch();
  try {
    for (const scene of wanted.length > 0 ? wanted : Object.keys(FLOWS)) {
      await visit(browser, scene);
      console.log(`${scene}: works`);
    }
  } finally {
    await browser.close();
  }
}

main().catch((error) => {
  console.error(error);
  process.exit(1);
});
