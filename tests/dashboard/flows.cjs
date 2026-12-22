/**
 * Uses the built panel in a real browser the way its owner does, and takes pictures on the way.
 *
 *     node tests/dashboard/flows.cjs FOLDER
 *
 * Like look.cjs it needs a global Playwright and is started by hand.
 */
const assert = require("node:assert/strict");
const { mkdirSync } = require("node:fs");
const { join } = require("node:path");
const { chromium } = require("playwright");
const { SCREENS, open, serve } = require("./look.cjs");

const folder = process.argv[2];

/** Every list unfolds, every chart answers to a finger and to the arrow keys. */
async function details(page, url, shot) {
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
  await page.getByRole("button", { name: "Pokaż starsze" }).click();
  await page.waitForFunction(() => document.querySelectorAll(".unfold").length > 90);
  // a desk with a few months behind it has no need for weeks, whatever period is chosen
  await page.getByRole("button", { name: "dwa lata" }).click();
  await settled(page);
  assert.deepEqual(await daily(page), { title: "Wynik każdej sesji", averages: 2 });
}

const settled = (page) => page.waitForFunction(() => !document.body.innerText.includes("Wczytuję"));
const daily = (page) =>
  page.evaluate(() => {
    const section = document.querySelector("section:has(.plot)");
    return { title: section.querySelector("h2").innerText, averages: section.querySelectorAll(".line").length };
  });

/** Two years of trading are drawn in weeks, sixty sessions one by one. */
async function periods(page, url, shot) {
  await page.goto(`${url}#/wyniki`);
  for (const [period, title, averages] of [["dwa lata", "Wynik każdego tygodnia", 0], ["60 sesji", "Wynik każdej sesji", 2]]) {
    await page.getByRole("button", { name: period }).click();
    await page.getByRole("heading", { name: title }).waitFor();
    assert.deepEqual(await daily(page), { title, averages });
    await shot(`period-${averages}`);
  }
}

/** Two deliberate steps stop the trading, and one of them can be taken back. */
async function kill(page, url, shot) {
  await page.goto(url);
  const stop = page.getByRole("button", { name: "Zatrzymaj handel" });
  await stop.click();
  await shot("kill-reason");
  const next = page.getByRole("button", { name: "Dalej" });
  assert.ok(await next.isDisabled(), "a reason is needed");
  await page.getByLabel("Własnymi słowami").fill("Sprawdzam, czy wyłącznik działa");
  await next.click();
  await shot("kill-confirm");
  await page.keyboard.press("Escape");
  assert.ok(await stop.isVisible(), "nothing was stopped");

  await stop.click();
  await page.getByLabel("Własnymi słowami").fill("Sprawdzam, czy wyłącznik działa");
  await next.click();
  // whatever goes wrong is told, never hidden, and leads back to the same question
  const now = "2027-01-05T15:07:12Z";
  const answers = [
    ["Handel NIE jest zatrzymany", { status: 503, json: { now, error: "Wyłącznik NIE zadziałał: dysk jest pełny" } }],
    ["Nie wiadomo, czy zadziałało", { status: 502, body: "Bad gateway" }],
  ];
  for (const [title, answer] of answers) {
    await page.route("**/api/kill", (route) => route.fulfill(answer), { times: 1 });
    await page.getByRole("button", { name: "Tak, zatrzymaj" }).click();
    await page.getByRole("heading", { name: title }).waitFor();
    await shot(`kill-${answer.status}`);
    await page.getByRole("button", { name: "Spróbuj jeszcze raz" }).click();
  }
  await page.getByRole("button", { name: "Tak, zatrzymaj" }).click();
  await page.getByRole("heading", { name: "Handel zatrzymany" }).waitFor();
  await shot("kill-done");
  await page.getByRole("button", { name: "Zamknij" }).click();
  await page.getByRole("heading", { name: "Zatrzymane wyłącznikiem" }).waitFor();
  assert.match(await page.locator(".state").innerText(), /Sprawdzam, czy wyłącznik działa/);
}

/** The server disappears: old numbers turn grey and every page says so, until it is back. */
async function lost(page, server, shot) {
  await page.goto(server.url);
  await page.getByRole("heading", { name: "Zatrzymane wyłącznikiem" }).waitFor();
  server.stop();
  await page.getByRole("heading", { name: "Brak połączenia z systemem" }).waitFor({ timeout: 40_000 });
  await shot("lost");
  await page.getByRole("link", { name: "Rynki" }).click();
  assert.equal(await page.locator("main.lost").count(), 1);
  assert.match(await page.locator(".pulse").innerText(), /Brak połączenia z systemem/);

  const again = await serve("normal", server.port);
  try {
    // nobody reloads the page of a monitor on the wall
    await page.locator(".pulse", { hasText: "dane sprzed" }).waitFor({ timeout: 20_000 });
    assert.equal(await page.locator("main.lost").count(), 0);
  } finally {
    again.stop();
  }
}

/** A server with one scene, and a phone that looks at it. */
async function visit(browser, scene, use) {
  const server = await serve(scene);
  try {
    const { page, complaints, close } = await open(browser, server.url, { viewport: SCREENS.phone, hasTouch: true });
    const shot = (name, part = page) => part.screenshot({ path: join(folder, `flow-${name}.png`) });
    const clean = (expected) => assert.deepEqual(complaints.filter((text) => !expected?.test(text)), []);
    await use({ page, server, shot, clean });
    await close();
  } finally {
    server.stop();
  }
}

async function main() {
  mkdirSync(folder, { recursive: true });
  const browser = await chromium.launch();
  try {
    await visit(browser, "extreme", async ({ page, server, shot, clean }) => {
      await periods(page, server.url, shot);
      clean();
    });
    await visit(browser, "normal", async ({ page, server, shot, clean }) => {
      await details(page, server.url, shot);
      clean();
      await kill(page, server.url, shot);
      clean(/status of 50[23]/);
      await lost(page, server, shot);
    });
    console.log("all flows work");
  } finally {
    await browser.close();
  }
}

main().catch((error) => {
  console.error(error);
  process.exit(1);
});
