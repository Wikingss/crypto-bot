import type { Schemas } from "../api";
import { month } from "../clock";
import { InR } from "../parts";
import { number } from "../numbers";
import { AXIS, type Drawing, Grid, Labels, Plot, gutter } from "./plot";
import { linear, path, segments, thin, ticks } from "./scale";

const HEIGHT = 150;

/** Months since the year 0, so that the months without data keep their place. */
const ordinal = (name: string) => Number(name.slice(0, 4)) * 12 + Number(name.slice(5, 7)) - 1;

/** The running sum of results in the lab, month by month. */
export function CurveChart({ name, curve }: { name: string; curve: Schemas["Curve"] }) {
  const { total_r, holdout_from } = curve;
  const months = curve.months.map(ordinal);
  const sealed = holdout_from === null ? Infinity : ordinal(holdout_from);
  const runs = segments([...months.keys()], (i) => months[i]!, 1);

  function draw(width: number): Drawing {
    const [low, high] = [Math.min(0, ...total_r), Math.max(0, ...total_r)];
    const marks = ticks(low, high, 3);
    const text = (value: number) => number(value, 0);
    const left = gutter(marks.map(text));
    const y = linear([low, high], [HEIGHT - AXIS - 6, 8]);
    const [first, last] = [months[0]!, months.at(-1)!];
    const x = linear([first, last], [left, width - 5]);
    const years = Array.from(
      { length: Math.floor(last / 12) + 1 - Math.ceil(first / 12) },
      (_, i) => Math.ceil(first / 12) + i,
    );
    const kept = new Set(
      thin(
        years.map((year) => x(year * 12)),
        46,
      ),
    );
    return {
      places: months.map(x),
      body: (
        <>
          {sealed <= last && (
            <rect className="sealed" x={x(sealed)} y={0} width={width - x(sealed)} height={HEIGHT - AXIS} />
          )}
          <Grid values={marks} y={y} left={left} right={width} text={text} />
          {runs.map((run) => (
            <path
              key={run[0]}
              className="line equity"
              d={path(
                run.map((i) => [x(months[i]!), total_r[i]!] as const),
                y,
              )}
            />
          ))}
          <Labels
            at={years
              .filter((year) => kept.has(x(year * 12)))
              .map((year) => ({ x: x(year * 12), text: String(year) }))}
            width={width}
            height={HEIGHT}
          />
        </>
      ),
    };
  }

  return (
    <figure>
      <figcaption>
        <b>{name}</b> <InR value={total_r.at(-1) ?? null} places={1} />
      </figcaption>
      <Plot
        name={`${name}: suma wyników w R.`}
        height={HEIGHT}
        draw={draw}
        tip={(i) => (
          <>
            <b>
              <InR value={total_r[i]!} places={1} />
            </b>
            <span>{month(curve.months[i]!)}</span>
            {months[i]! >= sealed && <span>dane odłożone na koniec</span>}
          </>
        )}
      />
    </figure>
  );
}
