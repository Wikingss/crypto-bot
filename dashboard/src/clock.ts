/** Moments as text. Times are always those of Warsaw, whatever zone the phone is in. */

import { plural } from "./numbers";

const SPACE = "\u00a0";
const WARSAW = "Europe/Warsaw";

const format = (options: Intl.DateTimeFormatOptions) => new Intl.DateTimeFormat("pl-PL", options);
const HOUR = format({ timeZone: WARSAW, hour: "2-digit", minute: "2-digit" });
const SECONDS = format({ timeZone: WARSAW, hour: "2-digit", minute: "2-digit", second: "2-digit" });
const DATE = format({ timeZone: WARSAW, day: "numeric", month: "short", year: "numeric" });
const DAY = format({ timeZone: "UTC", weekday: "short", day: "numeric", month: "short", year: "numeric" });
const MONTH = format({ timeZone: "UTC", month: "long", year: "numeric" });
const SHORT_MONTH = format({ timeZone: "UTC", month: "short", year: "numeric" });
const IN_NEW_YORK = new Intl.DateTimeFormat("en-CA", {
  timeZone: "America/New_York",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  hourCycle: "h23",
});

type Part = Intl.DateTimeFormatPartTypes;

function parts(of: Intl.DateTimeFormat, when: number, ...wanted: Part[]): string[] {
  const found = of.formatToParts(when);
  return wanted.map((type) => found.find((p) => p.type === type)?.value ?? "");
}

const year = (when: number) => parts(DATE, when, "year")[0];

export function hour(time: string, { seconds = false } = {}): string {
  return (seconds ? SECONDS : HOUR).format(Date.parse(time));
}

/** The hour, preceded by the date when that is not today, and by the year when it is not this one. */
export function moment(time: string, now: number, options: { seconds?: boolean } = {}): string {
  const when = Date.parse(time);
  if (DATE.format(when) === DATE.format(now)) return hour(time, options);
  return `${date(time, now)},${SPACE}${hour(time, options)}`;
}

/**
 * A mark on an axis of time with this many seconds between the marks. Where a day has begun since the one
 * before, its date says more than the hour.
 */
export function mark(when: number, step: number, now: number): string {
  const time = new Date(when).toISOString();
  const name = date(time, now);
  return name === date(new Date(when - step * 1000).toISOString(), now) ? hour(time) : name;
}

/** From one moment to another. The date stands once when both are on the same day. */
export function period(start: string, stop: string, now: number): string {
  const same = DATE.format(Date.parse(start)) === DATE.format(Date.parse(stop));
  return same ? `${moment(start, now)}–${hour(stop)}` : `${moment(start, now)} – ${moment(stop, now)}`;
}

export function date(time: string, now: number): string {
  const when = Date.parse(time);
  const [d, m, y] = parts(DATE, when, "day", "month", "year");
  return [d, m, ...(y === year(now) ? [] : [y])].join(SPACE);
}

/**
 * Sentences of the program name hours in UTC, the panel only Polish ones. `said` is when the sentence was
 * written: an hour without a date belongs to that day, which matters when the clocks have changed since.
 */
export function inWarsaw(text: string, said: string): string {
  const on = (day: string, time: string) => `${day}T${time}:00Z`;
  return text
    .replace(
      /(\d{4}-\d\d-\d\d) (\d\d:\d\d)-(\d\d:\d\d) UTC/g,
      (_, day: string, start: string, stop: string) =>
        `${date(on(day, start), Date.parse(said))},${SPACE}${hour(on(day, start))}–${hour(on(day, stop))}`,
    )
    .replace(/(\d\d:\d\d) UTC/g, (_, time: string) => hour(on(said.slice(0, 10), time)));
}

/** A trading day as the API names it, for example 2027-01-05. */
export function day(name: string, now: number): string {
  const [w, d, m, y] = parts(DAY, Date.parse(`${name}T12:00:00Z`), "weekday", "day", "month", "year");
  return [w, d, m, ...(y === year(now) ? [] : [y])].join(SPACE);
}

/** For example 2027-01. */
export function month(name: string, { short = false } = {}): string {
  return (short ? SHORT_MONTH : MONTH).format(Date.parse(`${name}-15T12:00:00Z`)).replace(" ", SPACE);
}

/** The trading day a moment belongs to: from 17:00 in New York on it is the next one. */
export function sessionOf(time: string): string {
  const [y, m, d, h] = parts(IN_NEW_YORK, Date.parse(time), "year", "month", "day", "hour").map(Number);
  const start = Date.UTC(y ?? 0, (m ?? 1) - 1, (d ?? 1) + ((h ?? 0) >= 17 ? 1 : 0));
  return new Date(start).toISOString().slice(0, 10);
}

export function span(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  if (s < 120) return `${s}${SPACE}s`;
  if (s < 7200) return `${Math.floor(s / 60)}${SPACE}min`;
  if (s < 172_800) return `${Math.floor(s / 3600)}${SPACE}godz.`;
  return plural(Math.floor(s / 86_400), "dzień", "dni", "dni");
}

export function ago(seconds: number): string {
  return `${span(seconds)}${SPACE}temu`;
}

/** When an answer came, on both clocks of the browser. */
export interface Arrival {
  wall: number;
  steady: number;
}

export function arrival(): Arrival {
  return { wall: Date.now(), steady: performance.now() };
}

/**
 * Seconds since an arrival. The steady clock may stand still while a phone sleeps and the clock on the
 * wall may be set back, so the longer of the two counts: old data must not look young.
 */
export function since(then: Arrival): number {
  return Math.max(performance.now() - then.steady, Date.now() - then.wall, 0) / 1000;
}
