/**
 * Takes pictures of every page of the built panel in one scene and reports what a machine can see, on phones
 * that are smaller than the one in the pictures as well.
 *
 *     node tests/dashboard/look.cjs FOLDER normal [page ...]
 *
 * Needs a global Playwright with Chromium; the project itself does not depend on it. Exits with 1 when the
 * browser complained, the page is wider than the screen or something was asked outside of this computer.
 */
const { spawn } = require("node:child_process");
const { mkdirSync } = require("node:fs");
const { createServer } = require("node:net");
const { join, resolve } = require("node:path");
const { chromium } = require("playwright");

const ROOT = resolve(__dirname, "../..");
const PYTHON = join(ROOT, ".venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
const PAGES = ["", "wyniki", "decyzje", "rynki", "strategie", "ai", "alerty"];
const SCREENS = { phone: { width: 390, height: 844 }, monitor: { width: 1440, height: 900 } };
const SMALLER = [360, 320];

function freePort() {
  return new Promise((done) => {
    const server = createServer().listen(0, "127.0.0.1", () => {
      const { port } = server.address();
      server.close(() => done(port));
    });
  });
}

/** Starts the real server with a made-up desk behind it. */
async function serve(scene, port) {
  port ??= await freePort();
  const server = spawn(PYTHON, ["-m", "tests.dashboard.scenes", scene, "--port", String(port)], { cwd: ROOT });
  const url = `http://127.0.0.1:${port}/`;
  let said = "";
  server.stderr.on("data", (text) => (said += text));
  for (let i = 0; i < 200; i++) {
    if (server.exitCode !== null) throw new Error(said);
    if (await fetch(`${url}api/health`).catch(() => null)) return { url, port, stop: () => server.kill("SIGINT") };
    await new Promise((done) => setTimeout(done, 200));
  }
  server.kill();
  throw new Error(`${scene}: the server does not answer\n${said}`);
}

/** Parts of the page that do not fit into its width; only a table may be moved inside of its own frame. */
const sticksOut = (page) =>
  page.evaluate(async () => {
    // a chart takes on a new width only after the page has been laid out in it
    await new Promise((done) => setTimeout(done, 100));
    const extra = (part) => part.scrollWidth - part.clientWidth;
    const parts = { page: document.documentElement, navigation: document.querySelector("nav") };
    return Object.entries(parts).filter(([, part]) => extra(part) > 0).map(([name, part]) => `${name} by ${extra(part)}px`);
  });

/** A page that writes down everything the browser objects to. */
async function open(browser, url, options) {
  const context = await browser.newContext({ locale: "en-GB", timezoneId: "Asia/Tokyo", ...options });
  const page = await context.newPage();
  const complaints = [];
  page.on("console", (m) => ["error", "warning"].includes(m.type()) && complaints.push(m.text()));
  page.on("pageerror", (error) => complaints.push(String(error)));
  page.on("request", (r) => r.url().startsWith(url) || complaints.push(`asked outside: ${r.url()}`));
  return { page, complaints, close: () => context.close() };
}

async function look(folder, scene, wanted) {
  mkdirSync(folder, { recursive: true });
  const server = await serve(scene);
  const browser = await chromium.launch();
  let clean = true;
  try {
    for (const [screen, viewport] of Object.entries(SCREENS))
      for (const colorScheme of ["light", "dark"]) {
        const { page, complaints, close } = await open(browser, server.url, { viewport, colorScheme });
        for (const name of wanted.length > 0 ? wanted : PAGES) {
          await page.goto(`${server.url}#/${name === "teraz" ? "" : name}`);
          await page.waitForLoadState("networkidle");
          await page.waitForFunction(() => !document.body.innerText.includes("Wczytuję"));
          await page.waitForTimeout(150);
          await page.screenshot({ path: join(folder, `${scene}-${name || "teraz"}-${screen}-${colorScheme}.png`), fullPage: true });
          // colours change no widths, so one of them is enough here
          const widths = screen === "phone" && colorScheme === "light" ? [viewport.width, ...SMALLER] : [viewport.width];
          for (const width of widths) {
            await page.setViewportSize({ ...viewport, width });
            for (const part of await sticksOut(page)) complaints.push(`${name || "teraz"}: ${part} wider than ${width}px`);
          }
          await page.setViewportSize(viewport);
        }
        for (const text of new Set(complaints)) console.log(`${scene} ${screen} ${colorScheme}: ${text}`);
        clean &&= complaints.length === 0;
        await close();
      }
  } finally {
    await browser.close();
    server.stop();
  }
  console.log(`${scene}: ${clean ? "clean" : "see above"}`);
  return clean;
}

module.exports = { serve, open, SCREENS };

if (require.main === module) {
  const [folder, scene, ...wanted] = process.argv.slice(2);
  look(folder, scene, wanted).then(
    (clean) => process.exit(clean ? 0 : 1),
    (error) => {
      console.error(error);
      process.exit(1);
    },
  );
}
