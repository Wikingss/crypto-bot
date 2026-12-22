import { InR, Money } from "../parts";
import { day } from "../clock";
import { count, number, result } from "../numbers";
import { AXIS, type Drawing, Grid, Labels, Plot, gutter } from "./plot";
import { type Bar, linear, thin, ticks } from "./scale";

const HEIGHT = 200;

interface Props {
  bars: readonly Bar[];
  /** A bar covers a week instead of one session. */
  weeks: boolean;
  currency: string | null;
  now: number;
}

/** The result of every session with the running averages, or of every week. */
export function DailyChart({ bars, weeks, currency, now }: Props) {
  const averages = (["mean_20", "mean_60"] as const).filter((name) => bars.some((b) => b[name] !== null));

  function draw(width: number): Drawing {
    const values = bars.flatMap((b) => [b.net, ...averages.map((name) => b[name] ?? 0)]);
    const [low, high] = [Math.min(0, ...values), Math.max(0, ...values)];
    const marks = ticks(low, high, 4);
    const places = Math.max(...marks.map((m) => (Number.isInteger(m) ? 0 : 2)));
    const text = (value: number) => number(value, places);
    const left = gutter(marks.map(text));
    const y = linear([low, high], [HEIGHT - AXIS - 6, 8]);
    const pitch = (width - left) / bars.length;
    const x = (i: number) => left + (i + 0.5) * pitch;
    const thick = Math.min(24, Math.max(1, pitch - (pitch >= 5 ? 2 : pitch >= 3 ? 1 : 0)));
    const at = thin(bars.map((_, i) => x(i)), 84).map((place) => ({
      x: place,
      text: day(bars[Math.round((place - left) / pitch - 0.5)]!.day, now).replace(/^\S+\s/, ""),
    }));
    return {
      places: bars.map((_, i) => x(i)),
      body: (
        <>
          <Grid values={marks} y={y} left={left} right={width} text={text} />
          {bars.map((bar, i) => (
            <path
              key={bar.day}
              className={`${bar.net < 0 ? "loss" : "gain"} ${bar.finished ? "" : "running"}`}
              d={column(x(i) - thick / 2, thick, y(0), y(bar.net))}
            />
          ))}
          {averages.map((name) => (
            <path key={name} className={`line ${name}`} d={path(bars.map((b, i) => [x(i), b[name]] as const), y)} />
          ))}
          <Labels at={at} width={width} height={HEIGHT} />
        </>
      ),
    };
  }

  return (
    <>
      <ul className="legend">
        <li className="gain">zysk</li>
        <li className="loss">strata</li>
        {averages.map((name) => (
          <li key={name} className={name}>
            średnio na sesję, ostatnie {name.slice(5)}
          </li>
        ))}
      </ul>
      <Plot
        name={weeks ? "Wynik każdego tygodnia." : "Wynik każdej sesji razem ze średnią."}
        height={HEIGHT}
        draw={draw}
        tip={(i) => {
          const bar = bars[i]!;
          return (
            <>
              <b>
                <Money value={bar.net} currency={currency} />
              </b>
              <span>
                {day(bar.day, now)}
                {bar.last !== bar.day && ` – ${day(bar.last, now)}`}
                {!bar.finished && ", jeszcze trwa"}
              </span>
              <span>
                <InR value={bar.r} />, transakcje: {count(bar.trades)}
              </span>
              {averages.map((name) => (
                <span key={name}>
                  średnia {name.slice(5)}: {result(bar[name], null)}
                </span>
              ))}
            </>
          );
        }}
      />
    </>
  );
}

/** A bar that stands on the zero line and is rounded at its other end. */
function column(x: number, width: number, zero: number, end: number): string {
  const r = Math.min(4, width / 2, Math.abs(end - zero));
  const back = end < zero ? r : -r;
  return `M${x} ${zero}V${end + back}q0 ${-back} ${r} ${-back}h${width - 2 * r}q${r} 0 ${r} ${back}V${zero}z`;
}

/** A line that is interrupted where a value is missing. */
export function path(points: readonly (readonly [number, number | null])[], y: (value: number) => number): string {
  let pen = "M";
  let line = "";
  for (const [x, value] of points) {
    if (value === null) pen = "M";
    else {
      line += `${pen}${x.toFixed(1)} ${y(value).toFixed(1)}`;
      pen = "L";
    }
  }
  return line;
}
