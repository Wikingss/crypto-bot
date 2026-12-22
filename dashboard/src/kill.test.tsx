import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { stop } from "./kill";

const fetched = vi.fn<(url: string, init: RequestInit) => Promise<Response>>();
beforeEach(() => vi.stubGlobal("fetch", fetched));
afterEach(() => vi.unstubAllGlobals());

const NOW = "2027-01-05T15:00:00Z";
const stopped = (journaled: boolean) =>
  Response.json({ now: NOW, journaled, kill: { engaged: true, reason: "x", since: NOW, actor: "panel" } });

test("the stop is sent with the header that a foreign page cannot send", async () => {
  fetched.mockResolvedValueOnce(stopped(true));
  expect(await stop("dziwne spready")).toEqual({ kind: "stopped", journaled: true });
  const [url, init] = fetched.mock.lastCall!;
  expect(url).toBe("api/kill");
  expect(init).toMatchObject({
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Desk": "kill" },
    body: '{"reason":"dziwne spready"}',
  });
});

test("stopped without an entry in the journal is still stopped", async () => {
  fetched.mockResolvedValueOnce(stopped(false));
  expect(await stop("x")).toEqual({ kind: "stopped", journaled: false });
});

test("a refusal is told in the words of the server", async () => {
  fetched.mockResolvedValueOnce(
    Response.json({ now: NOW, error: "Wyłącznik NIE zadziałał: x" }, { status: 503 }),
  );
  expect(await stop("x")).toEqual({ kind: "refused", text: "Wyłącznik NIE zadziałał: x" });
});

test("without an answer nobody knows, and the panel does not pretend", async () => {
  fetched.mockRejectedValueOnce(new TypeError("Failed to fetch"));
  expect(await stop("x")).toEqual({ kind: "unknown" });
  // a proxy that answers instead of the server proves nothing either
  fetched.mockResolvedValueOnce(new Response("<html>Bad gateway</html>", { status: 502 }));
  expect(await stop("x")).toEqual({ kind: "unknown" });
});

test("a busy database gets the time that the server may need", async () => {
  vi.useFakeTimers();
  fetched.mockImplementationOnce(
    (_, init) =>
      new Promise((_done, refuse) =>
        init.signal!.addEventListener("abort", () => refuse(init.signal!.reason)),
      ),
  );
  const told = vi.fn();
  void stop("x").then(told);
  await vi.advanceTimersByTimeAsync(10_000);
  expect(told).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(10_000);
  expect(told).toHaveBeenCalledWith({ kind: "unknown" });
  vi.useRealTimers();
});
