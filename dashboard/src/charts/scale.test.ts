import { expect, test } from "vitest";
import { linear, path, segments, thin, ticks, times, weekly } from "./scale";

test("ticks are round numbers inside the data", () => {
  expect(ticks(-7.2, 11.6, 4)).toEqual([-5, 0, 5, 10]);
  expect(ticks(998.4, 1043.1, 4)).toEqual([1000, 1010, 1020, 1030, 1040]);
  expect(ticks(0, 0.0137, 4)).toEqual([0, 0.005, 0.01]);
  expect(ticks(-3_400_000, 0, 3)).toEqual([-3_000_000, -2_000_000, -1_000_000, 0]);
  // one value only: there is no span to divide
  expect(ticks(5, 5, 4)).toEqual([5]);
});

test("a scale maps the ends of the data to the ends of the drawing", () => {
  const y = linear([0, 10], [100, 20]);
  expect([y(0), y(5), y(10)]).toEqual([100, 60, 20]);
  // an account that has never moved is a line in the middle, not a division by zero
  expect(linear([7, 7], [100, 20])(7)).toBe(60);
});

test("points are joined only when nothing is missing between them", () => {
  const minute = (at: number) => at;
  expect(segments([0, 1, 2, 9, 10, 30], minute, 1.5)).toEqual([[0, 1, 2], [9, 10], [30]]);
  // readings are not made to the second
  expect(segments([0, 1.4], minute, 1.5)).toHaveLength(1);
  expect(segments([], minute, 1.5)).toEqual([]);
});

test("a line breaks where a value is missing, and a value without neighbours is still there", () => {
  const y = (value: number) => 100 - value;
  const line = [null, 5, 6, null, 7].map((value, i) => [i * 10, value] as const);
  expect(path(line, y)).toBe("M10.0 95.0L20.0 94.0M37.0 93.0h6");
  expect(path([[0, null]], y)).toBe("");
});

test("a long period is shown in weeks, and an average per session does not stand beside their sums", () => {
  const day = (name: string, net: number, more = {}) => ({
    day: name,
    net,
    r: net / 2,
    trades: 1,
    finished: true,
    mean_20: null,
    mean_60: null,
    ...more,
  });
  const rows = [
    day("2026-12-31", 5),
    day("2027-01-04", 1),
    day("2027-01-05", -2, { mean_20: 0.5 }),
    day("2027-01-08", 4, { mean_20: 0.7, mean_60: 0.2, finished: false }),
    day("2027-01-11", 9),
  ];
  expect(weekly(rows)).toEqual([
    { ...day("2026-12-31", 5), last: "2026-12-31" },
    {
      day: "2027-01-04",
      last: "2027-01-08",
      net: 3,
      r: 1.5,
      trades: 3,
      finished: false,
      mean_20: null,
      mean_60: null,
    },
    { ...day("2027-01-11", 9), last: "2027-01-11" },
  ]);
});

test("labels are left out rather than drawn over each other", () => {
  expect(thin([0, 10, 20, 30, 40], 15)).toEqual([0, 20, 40]);
  expect(thin([0, 100, 104], 15)).toEqual([0, 100]);
  expect(thin([], 15)).toEqual([]);
});

test("the axis of time is divided into whole hours, days or weeks", () => {
  const at = (text: string) => Date.parse(text);
  const shown = (from: string, to: string, count: number) => {
    const { step, marks } = times(at(from), at(to), count);
    return [step / 3600, ...marks.map((t) => new Date(t).toISOString().slice(5, 16))];
  };
  expect(shown("2027-01-05T08:10:00Z", "2027-01-05T15:07:00Z", 4)).toEqual([
    2,
    "01-05T10:00",
    "01-05T12:00",
    "01-05T14:00",
  ]);
  expect(shown("2026-12-29T08:00:00Z", "2027-01-05T15:00:00Z", 4)).toEqual([
    48,
    "12-31T00:00",
    "01-02T00:00",
    "01-04T00:00",
  ]);
  expect(times(5, 5, 4).marks).toEqual([]);
});
