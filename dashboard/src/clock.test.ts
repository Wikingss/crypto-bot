import { afterEach, expect, test, vi } from "vitest";
import {
  ago,
  arrival,
  dateOf,
  dates,
  day,
  hour,
  inHours,
  inWarsaw,
  marks,
  moment,
  month,
  period,
  sessionOf,
  since,
  span,
  until,
} from "./clock";

const NOW = Date.parse("2027-01-05T15:00:00Z");
const plain = (text: string) => text.replaceAll("\u00a0", " ");

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

test("times are shown in Warsaw, in winter and in summer", () => {
  expect(hour("2027-01-05T21:45:00Z")).toBe("22:45");
  expect(hour("2027-07-05T20:45:00Z")).toBe("22:45");
  expect(hour("2027-01-05T14:30:07.250000Z", { seconds: true })).toBe("15:30:07");
});

test("a moment carries its date unless it is today in Warsaw", () => {
  expect(plain(moment("2027-01-05T14:00:00Z", NOW))).toBe("15:00");
  expect(plain(moment("2027-01-04T22:59:00Z", NOW))).toBe("4 sty, 23:59");
  // still the 4th in New York and in UTC, already the 5th in Poland
  expect(plain(moment("2027-01-04T23:01:00Z", NOW))).toBe("00:01");
  expect(plain(moment("2026-12-24T14:00:00Z", NOW))).toBe("24 gru 2026, 15:00");
});

test("a period names its day once when it begins and ends on the same one in Warsaw", () => {
  expect(plain(period("2027-01-06T18:45:00Z", "2027-01-06T20:30:00Z", NOW))).toBe("6 sty, 19:45–21:30");
  expect(plain(period("2027-01-05T18:45:00Z", "2027-01-05T20:30:00Z", NOW))).toBe("19:45–21:30");
  expect(plain(period("2027-01-06T22:30:00Z", "2027-01-06T23:30:00Z", NOW))).toBe(
    "6 sty, 23:30 – 7 sty, 00:30",
  );
});

test("days to come are counted like the pages of a calendar", () => {
  const left = (time: string) => plain(until(time, NOW));
  expect(left("2027-01-05T16:00:00Z")).toBe("60 min");
  expect(left("2027-01-06T19:00:00Z")).toBe("28 godz.");
  // from Tuesday afternoon to Friday at half past two
  expect(left("2027-01-08T13:30:00Z")).toBe("3 dni");
  expect(left("2027-01-07T19:00:00Z")).toBe("2 dni");
});

test("the date in Warsaw is written like a trading day but begins at midnight", () => {
  expect(dateOf("2027-01-05T22:20:00Z")).toBe("2027-01-05");
  expect(dateOf("2027-01-05T23:01:00Z")).toBe("2027-01-06");
  expect(dateOf("2027-07-05T22:01:00Z")).toBe("2027-07-06");
});

test("dates under an axis name a year once, and this one only next to another", () => {
  const axis = (...days: string[]) => dates(days, NOW).map(plain);
  expect(axis("2027-01-04", "2027-01-05")).toEqual(["4 sty", "5 sty"]);
  expect(axis("2026-12-07", "2026-12-14", "2027-01-04", "2027-01-05")).toEqual([
    "7 gru 2026",
    "14 gru",
    "4 sty 2027",
    "5 sty",
  ]);
});

test("an axis of hours says where a new day begins", () => {
  const axis = (hours: number, ...times: string[]) =>
    marks(times.map(Date.parse), hours * 3600, NOW).map(plain);
  expect(axis(6, "2027-01-04T18:00:00Z", "2027-01-05T00:00:00Z", "2027-01-05T06:00:00Z")).toEqual([
    "19:00",
    "5 sty",
    "07:00",
  ]);
  // days apart, every mark is a new one
  expect(axis(48, "2026-12-28T00:00:00Z", "2026-12-30T00:00:00Z", "2027-01-01T00:00:00Z")).toEqual([
    "28 gru 2026",
    "30 gru",
    "1 sty 2027",
  ]);
});

test("hours that the program names in UTC become those of Warsaw", () => {
  const winter = "2027-01-05T15:07:00Z";
  expect(plain(inWarsaw("przerwa w handlu 2027-01-06 18:45-20:30 UTC: szef Fed", winter))).toBe(
    "przerwa w handlu 6 sty, 19:45–21:30: szef Fed",
  );
  expect(inWarsaw("pozycje zamykane sa o 20:55 UTC", winter)).toBe("pozycje zamykane sa o 21:55");
  // an old entry keeps the hour that was valid on its own day
  expect(inWarsaw("pozycje zamykane sa o 20:55 UTC", "2026-07-06T15:07:00Z")).toBe(
    "pozycje zamykane sa o 22:55",
  );
  expect(inWarsaw("sygnal sprzed 2 s, spread 0,4", winter)).toBe("sygnal sprzed 2 s, spread 0,4");
});

test("a long wait that the program counts in minutes is told in hours and days", () => {
  expect(plain(inHours("brak nowych notowan od 2760 min"))).toBe("brak nowych notowan od 46 godz.");
  expect(plain(inHours("brak nowych notowan od 3000 min"))).toBe("brak nowych notowan od 2 dni");
  expect(inHours("brak nowych notowan od 45 min")).toBe("brak nowych notowan od 45 min");
  expect(inHours("wczytywanie historii")).toBe("wczytywanie historii");
});

test("a trading day is a plain date and never moves with the time zone", () => {
  expect(plain(day("2027-01-05", NOW))).toBe("wt. 5 sty");
  expect(plain(day("2026-12-31", NOW))).toBe("czw. 31 gru 2026");
  expect(plain(month("2027-01"))).toBe("styczeń 2027");
  expect(plain(month("2026-11", { short: true }))).toBe("lis 2026");
});

test("the trading day begins at 17:00 in New York", () => {
  expect(sessionOf("2027-01-05T21:59:00Z")).toBe("2027-01-05");
  expect(sessionOf("2027-01-05T22:00:00Z")).toBe("2027-01-06");
  // Sunday evening belongs to Monday, also when only America has changed its clocks
  expect(sessionOf("2027-03-14T21:30:00Z")).toBe("2027-03-15");
  expect(sessionOf("2026-12-31T22:30:00Z")).toBe("2027-01-01");
});

test("ages are told in the largest unit that still says something", () => {
  expect([0, 59, 119, 120, 7199, 7200, 172_799, 172_800, 9e6].map((s) => plain(span(s)))).toEqual([
    "0 s",
    "59 s",
    "119 s",
    "2 min",
    "119 min",
    "2 godz.",
    "47 godz.",
    "2 dni",
    "104 dni",
  ]);
  expect(plain(ago(3.7))).toBe("3 s temu");
});

test("a phone that slept does not make old data look young", () => {
  vi.useFakeTimers({ now: NOW });
  const steady = vi.spyOn(performance, "now").mockReturnValue(1000);
  const then = arrival();
  // the clock of the browser stood still for three hours, the clock on the wall did not
  vi.setSystemTime(NOW + 3 * 3600_000);
  steady.mockReturnValue(3000);
  expect(since(then)).toBe(3 * 3600);
  // and a wall clock that was set back does not make the age negative
  vi.setSystemTime(NOW - 3600_000);
  expect(since(then)).toBe(2);
});
