import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { Feed, merge } from "./feed";

interface Body {
  now: string;
  value: number;
}

const answered = (value: number) => Response.json({ now: "2027-01-05T15:00:00Z", value } satisfies Body);
const fetched = vi.fn<(url: string, init: RequestInit) => Promise<Response>>();
let page: EventTarget & { hidden: boolean };

function show(visible: boolean) {
  page.hidden = !visible;
  page.dispatchEvent(new Event("visibilitychange"));
}

beforeEach(() => {
  vi.useFakeTimers();
  page = Object.assign(new EventTarget(), { hidden: false });
  vi.stubGlobal("document", page);
  vi.stubGlobal("fetch", fetched);
  fetched.mockReset();
  fetched.mockImplementation(async () => answered(1));
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const settle = () => vi.advanceTimersByTimeAsync(0);
const pass = (seconds: number) => vi.advanceTimersByTimeAsync(seconds * 1000);

test("asks at once and then again some time after every answer", async () => {
  const feed = new Feed<Body>("api/x", 5);
  const told = vi.fn();
  feed.subscribe(told);
  await settle();
  expect(feed.answer).toMatchObject({ data: { value: 1 }, failure: null });
  expect(told).toHaveBeenCalled();
  await pass(4.9);
  expect(fetched).toHaveBeenCalledTimes(1);
  fetched.mockImplementation(async () => answered(2));
  await pass(0.2);
  expect(feed.answer.data?.value).toBe(2);
  expect(fetched.mock.calls.map(([url]) => url)).toEqual(["api/x", "api/x"]);
});

test("nobody listens, nobody asks", async () => {
  const feed = new Feed<Body>("api/x", 5);
  const leave = feed.subscribe(() => {});
  await settle();
  leave();
  await pass(60);
  expect(fetched).toHaveBeenCalledTimes(1);
  // whoever comes back sees the last answer at once, and a new one when that is old
  feed.subscribe(() => {});
  expect(feed.answer.data?.value).toBe(1);
  await settle();
  expect(fetched).toHaveBeenCalledTimes(2);
});

test("a second listener does not cause a second question", async () => {
  const feed = new Feed<Body>("api/x", 60);
  feed.subscribe(() => {});
  feed.subscribe(() => {});
  await settle();
  await pass(10);
  feed.subscribe(() => {});
  await settle();
  expect(fetched).toHaveBeenCalledTimes(1);
});

test("rests while the page is hidden and asks at once when it is seen again", async () => {
  const feed = new Feed<Body>("api/x", 5);
  feed.subscribe(() => {});
  await settle();
  show(false);
  await pass(3600);
  expect(fetched).toHaveBeenCalledTimes(1);
  show(true);
  await settle();
  expect(fetched).toHaveBeenCalledTimes(2);
  await pass(5);
  expect(fetched).toHaveBeenCalledTimes(3);
});

test("a question that the phone slept through is asked again", async () => {
  // the network was cut in the middle, so this answer never comes
  fetched.mockImplementationOnce(() => new Promise(() => {}));
  const feed = new Feed<Body>("api/x", 5);
  feed.subscribe(() => {});
  await settle();
  show(false);
  show(true);
  await settle();
  expect(feed.answer.data?.value).toBe(1);
});

test("a failure keeps the last answer, its age and the reason", async () => {
  const feed = new Feed<Body>("api/x", 5);
  feed.subscribe(() => {});
  await settle();
  const { came } = feed.answer;
  fetched.mockImplementation(async () =>
    Response.json({ now: "2027-01-05T15:00:05Z", error: "Baza danych jest zajęta." }, { status: 503 }),
  );
  await pass(5);
  expect(feed.answer).toEqual({
    data: { now: expect.any(String), value: 1 },
    came,
    failure: "Baza danych jest zajęta.",
  });
  // and it goes on asking
  fetched.mockImplementation(async () => answered(3));
  await pass(5);
  expect(feed.answer).toMatchObject({ data: { value: 3 }, failure: null });
});

test("what is asked once a minute recovers within seconds, not a minute after everything else", async () => {
  const feed = new Feed<Body>("api/x", 60);
  feed.subscribe(() => {});
  await settle();
  fetched.mockImplementation(() => Promise.reject(new TypeError("Failed to fetch")));
  await pass(60);
  expect(feed.answer.failure).toBe("Serwer nie odpowiada.");
  fetched.mockImplementation(async () => answered(2));
  await pass(5);
  expect(feed.answer).toMatchObject({ data: { value: 2 }, failure: null });
  // and then it is as patient as before
  const asked = fetched.mock.calls.length;
  await pass(59);
  expect(fetched).toHaveBeenCalledTimes(asked);
});

test("a server that does not answer is given up after ten seconds", async () => {
  fetched.mockImplementation(
    (_url, init) =>
      new Promise((_, refuse) => init.signal!.addEventListener("abort", () => refuse(init.signal!.reason))),
  );
  const feed = new Feed<Body>("api/x", 5);
  feed.subscribe(() => {});
  await pass(9.9);
  expect(feed.answer.failure).toBeNull();
  await pass(0.2);
  expect(feed.answer.failure).toBe("Serwer nie odpowiada.");
});

test.each([
  ["no network", () => Promise.reject(new TypeError("Failed to fetch"))],
  ["a page of somebody else, such as the login of a hotel", async () => new Response("<html>Witamy</html>")],
  ["an error without a body", async () => new Response(null, { status: 502 })],
])("%s is told in Polish", async (_name, answer) => {
  fetched.mockImplementation(answer);
  const feed = new Feed<Body>("api/x", 5);
  feed.subscribe(() => {});
  await settle();
  expect(feed.answer.data).toBeNull();
  expect(feed.answer.failure).toMatch(/^Serwer nie odpowiada\.$|^Serwer odpowiedział w niezrozumiały sposób/);
});

test("a late answer to an abandoned question changes nothing", async () => {
  let release = (_: Response) => {};
  fetched.mockImplementationOnce(() => new Promise((done) => (release = done)));
  const feed = new Feed<Body>("api/x", 5);
  feed.subscribe(() => {});
  feed.refresh();
  await settle();
  expect(feed.answer.data?.value).toBe(1);
  release(answered(99));
  await settle();
  expect(feed.answer.data?.value).toBe(1);
});

test("older pages stay in the list when the first one is asked again", () => {
  const id = (n: number) => n;
  const first = { rows: [8, 7, 6], next: 6 };
  expect(merge(first, null, id)).toEqual(first);
  const both = merge(first, { rows: [6, 5, 4], next: 4 }, id);
  expect(both).toEqual({ rows: [8, 7, 6, 5, 4], next: 4 });
  // a new row pushes 6 off the first page, and it must not get lost between the pages
  expect(merge({ rows: [9, 8, 7], next: 7 }, both, id)).toEqual({ rows: [9, 8, 7, 6, 5, 4], next: 4 });
  // after a long sleep there would be a hole between the new rows and the old ones
  expect(merge({ rows: [90, 89], next: 89 }, both, id)).toEqual({ rows: [90, 89], next: 89 });
  expect(merge({ rows: [9], next: null }, { rows: [], next: null }, id)).toEqual({ rows: [9], next: null });
});
