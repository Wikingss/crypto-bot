import { expect, test } from "vitest";
import { overview } from "../test/samples";
import { sessionBefore, sessionTitle } from "./now";

const plain = (text: string) => text.replaceAll("\u00a0", " ");
const { today } = overview();

test("the session is called today only while it is today in Warsaw", () => {
  const title = (day: string, now: string, session = true) =>
    plain(sessionTitle({ ...today, day, session }, now));
  expect(title("2027-01-05", "2027-01-05T15:00:00Z")).toBe("Dziś, wt. 5 sty");
  // twenty past eleven on Tuesday: the session of Wednesday has begun, but nobody calls that today
  expect(title("2027-01-06", "2027-01-05T22:20:00Z")).toBe("Nowa sesja, śr. 6 sty");
  expect(title("2027-01-06", "2027-01-05T23:01:00Z")).toBe("Dziś, śr. 6 sty");
  expect(title("2027-01-09", "2027-01-09T11:00:00Z", false)).toBe("Bez sesji, sob. 9 sty");
  expect(title("2027-01-09", "2027-01-08T22:20:00Z", false)).toBe("Bez sesji, sob. 9 sty");
});

test("until something happens in a session, the one before it is told as well", () => {
  const rows = [
    { day: "2027-01-04", net: -5.12 },
    { day: "2027-01-05", net: 6.8 },
    { day: "2027-01-06", net: 0 },
  ];
  const fresh = { ...today, day: "2027-01-06", trades: 0, open_profit: 0 };
  expect(sessionBefore(rows, fresh)).toBe(rows[1]);
  // on a Saturday the last row is already the session before
  expect(sessionBefore(rows.slice(0, 2), { ...fresh, day: "2027-01-09" })).toBe(rows[1]);
  expect(sessionBefore(rows, { ...fresh, trades: 1 })).toBeUndefined();
  expect(sessionBefore(rows, { ...fresh, open_profit: 2.02 })).toBeUndefined();
  expect(sessionBefore([rows[2]!], fresh)).toBeUndefined();
});
