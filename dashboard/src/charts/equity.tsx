import type { Body } from "../api";
import { marks, moment } from "../clock";
import { amount, number } from "../numbers";
import { AXIS, type Drawing, Grid, Labels, Plot, gutter } from "./plot";
import { linear, path, segments, ticks, times } from "./scale";

const HEIGHT = 220;

/** The account over time. The band holds the readings that were left out between two points. */
export function EquityChart({ equity }: { equity: Body<"/api/equity"> }) {
  const { points, step_seconds, origin } = equity;
  const now = Date.parse(equity.now);
  const first = points[0]!;
  const runs = segments(points, (p) => Date.parse(p.time) / 1000, step_seconds);

  function draw(width: number): Drawing {
    const [low, high] = [Math.min(...points.map((p) => p.low)), Math.max(...points.map((p) => p.high))];
    const levels = ticks(low, high, 4);
    const text = (value: number) => number(value, levels.every(Number.isInteger) ? 0 : 2);
    const left = gutter(levels.map(text));
    const y = linear([low, high], [HEIGHT - AXIS - 8, 10]);
    const span = [Date.parse(first.time), Date.parse(points.at(-1)!.time)] as const;
    const x = linear(span, [left, width - 6]);
    const at = (p: { time: string }) => x(Date.parse(p.time));
    const axis = times(...span, Math.max(2, Math.floor((width - left) / 90)));
    const names = marks(axis.marks, axis.step, now);
    return {
      places: points.map(at),
      body: (
        <>
          <Grid values={levels} y={y} left={left} right={width} text={text} />
          {runs.map((run) => (
            <g key={run[0]!.time}>
              <path
                className="band"
                d={`M${[...run.map((p) => `${at(p)} ${y(p.high)}`), ...run.toReversed().map((p) => `${at(p)} ${y(p.low)}`)].join("L")}z`}
              />
              <path
                className="line equity"
                d={path(
                  run.map((p) => [at(p), p.equity] as const),
                  y,
                )}
              />
            </g>
          ))}
          <line className="start" x1={left} x2={width} y1={y(first.equity)} y2={y(first.equity)} />
          <circle className="end" cx={at(points.at(-1)!)} cy={y(points.at(-1)!.equity)} r="4" />
          <Labels
            at={axis.marks.map((t, i) => ({ x: x(t), text: names[i]! }))}
            width={width}
            height={HEIGHT}
          />
        </>
      ),
    };
  }

  return (
    <>
      <ul className="legend">
        <li className="equity">kapitał razem z otwartymi pozycjami</li>
        <li className="start">początek okresu: {amount(first.equity, origin.currency)}</li>
        {runs.length > 1 && <li className="gap">przerwa w linii: czas bez odczytów rachunku</li>}
      </ul>
      <Plot
        name="Kapitał rachunku w czasie."
        height={HEIGHT}
        draw={draw}
        tip={(i) => {
          const p = points[i]!;
          return (
            <>
              <b className="num">{amount(p.equity, origin.currency)}</b>
              <span>{moment(p.time, now)}</span>
              <span>saldo {amount(p.balance, null)}</span>
              {p.high > p.low && (
                <span>
                  od {amount(p.low, null)} do {amount(p.high, null)}
                </span>
              )}
              {p.open_risk > 0 && <span>otwarte ryzyko {amount(p.open_risk, null)}</span>}
            </>
          );
        }}
      />
    </>
  );
}
