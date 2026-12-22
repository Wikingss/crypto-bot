/** The arithmetic of the charts. */

import type { Schemas } from "../api";

type DayResult = Schemas["DayResult"];
export type Pair = readonly [number, number];

/** From a range of values to a range of pixels. */
export function linear([low, high]: Pair, [from, to]: Pair): (value: number) => number {
  if (high === low) return () => (from + to) / 2;
  return (value) => from + ((value - low) / (high - low)) * (to - from);
}

/** Multiples of 1, 2 or 5 within the range, at most one more than `count`. */
export function ticks(low: number, high: number, count: number): number[] {
  if (high <= low) return [low];
  for (let power = Math.floor(Math.log10((high - low) / count)); ; power++)
    for (const digit of [1, 2, 5]) {
      const step = digit * 10 ** power;
      const [first, last] = [Math.ceil(low / step), Math.floor(high / step)];
      if (last - first > count) continue;
      return Array.from({ length: last - first + 1 }, (_, i) => Number(((first + i) * step).toPrecision(12)));
    }
}

/** Runs of points that are at most `reach` apart. Where a reading is missing the line has to break. */
export function segments<P>(points: readonly P[], at: (point: P) => number, reach: number): P[][] {
  const runs: P[][] = [];
  let last = -Infinity;
  for (const point of points) {
    if (at(point) - last <= reach) runs.at(-1)!.push(point);
    else runs.push([point]);
    last = at(point);
  }
  return runs;
}

/** A line that is interrupted where a value is missing. A value without neighbours becomes a short dash. */
export function path(
  points: readonly (readonly [number, number | null])[],
  y: (value: number) => number,
): string {
  const known = (i: number) => (points[i]?.[1] ?? null) !== null;
  return points
    .map(([x, value], i) => {
      if (value === null) return "";
      const height = y(value).toFixed(1);
      if (known(i - 1)) return `L${x.toFixed(1)} ${height}`;
      return known(i + 1) ? `M${x.toFixed(1)} ${height}` : `M${(x - 3).toFixed(1)} ${height}h6`;
    })
    .join("");
}

/** Of labels at these places, those that leave each other enough room. */
export function thin(places: readonly number[], room: number): number[] {
  const kept: number[] = [];
  for (const place of places) if (kept.length === 0 || place - kept.at(-1)! >= room) kept.push(place);
  return kept;
}

export interface Bar extends DayResult {
  /** Last session that the bar covers; `day` is the first one. */
  last: string;
}

/**
 * Calendar weeks instead of sessions, for periods with more sessions than a screen has room for. The averages
 * are per session: on the axis of these sums they would look five times smaller than they are.
 */
export function weekly(rows: readonly DayResult[]): Bar[] {
  const weeks = new Map<number, Bar>();
  for (const row of rows) {
    // 1970-01-05 was a Monday
    const week = Math.floor((Date.parse(row.day) / 86_400_000 - 4) / 7);
    const sum = weeks.get(week);
    if (!sum) weeks.set(week, { ...row, last: row.day, mean_20: null, mean_60: null });
    else
      weeks.set(week, {
        ...sum,
        last: row.day,
        net: sum.net + row.net,
        r: sum.r + row.r,
        trades: sum.trades + row.trades,
        finished: row.finished,
      });
  }
  return [...weeks.values()];
}

const HOUR = 3600;
const STEPS = [1, 2, 3, 6, 12, 24, 48, 120, 168, 336, 720, 1440, 2160, 4320, 8760].map(
  (hours) => hours * HOUR,
);

/** Whole hours or days between two moments, at most about `count`. The step is in seconds. */
export function times(start: number, end: number, count: number): { step: number; marks: number[] } {
  const step = STEPS.find((s) => (end - start) / 1000 / s <= count) ?? STEPS.at(-1)!;
  const marks: number[] = [];
  for (let t = Math.ceil(start / 1000 / step) * step; t < end / 1000; t += step) marks.push(t * 1000);
  return { step, marks };
}
