/** The frame of every chart: its width, the marker under the finger, the mouse or the arrow keys. */

import {
  type KeyboardEvent,
  type PointerEvent,
  type ReactNode,
  useLayoutEffect,
  useRef,
  useState,
} from "react";

export interface Drawing {
  body: ReactNode;
  /** Horizontal places that can be pointed at, from left to right. */
  places: readonly number[];
}

interface Props {
  /** What the chart shows, in one sentence. */
  name: string;
  height: number;
  draw: (width: number) => Drawing;
  /** What is known about one of the places. */
  tip: (index: number) => ReactNode;
}

export function Plot({ name, height, draw, tip }: Props) {
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  const [chosen, choose] = useState<number | null>(null);
  useLayoutEffect(() => {
    const element = box.current!;
    const measure = () => setWidth(element.clientWidth);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  const { body, places } = width > 0 ? draw(width) : { body: null, places: [] };
  const place = chosen === null ? undefined : places[chosen];

  function point(event: PointerEvent<HTMLDivElement>) {
    const x = event.clientX - event.currentTarget.getBoundingClientRect().left;
    let nearest = 0;
    places.forEach((p, i) => {
      if (Math.abs(p - x) < Math.abs(places[nearest]! - x)) nearest = i;
    });
    choose(nearest);
  }

  function press(event: KeyboardEvent<HTMLDivElement>) {
    const last = places.length - 1;
    const now = Math.min(chosen ?? last + 1, last + 1);
    const next = { ArrowLeft: Math.max(now - 1, 0), ArrowRight: Math.min(now + 1, last), Home: 0, End: last }[
      event.key
    ];
    if (event.key === "Escape") choose(null);
    else if (next === undefined) return;
    else choose(next);
    event.preventDefault();
  }

  return (
    <div
      ref={box}
      className="plot"
      role="group"
      aria-label={`${name} Strzałki w lewo i w prawo pokazują kolejne wartości.`}
      tabIndex={0}
      onPointerMove={point}
      onPointerDown={point}
      onPointerLeave={(event) => event.pointerType === "mouse" && choose(null)}
      onKeyDown={press}
      onBlur={() => choose(null)}
    >
      <svg width={width} height={height} aria-hidden="true">
        {body}
        {place !== undefined && <line className="cross" x1={place} x2={place} y1={0} y2={height - AXIS} />}
      </svg>
      <div role="status">
        {place !== undefined && (
          <div
            className="tip"
            style={place < width / 2 ? { left: place + 10 } : { right: width - place + 10 }}
          >
            {tip(chosen!)}
          </div>
        )}
      </div>
    </div>
  );
}

/** Room under the drawing for the labels of the axis. */
export const AXIS = 20;

interface GridProps {
  values: readonly number[];
  y: (value: number) => number;
  left: number;
  right: number;
  text: (value: number) => string;
}

export function Grid({ values, y, left, right, text }: GridProps) {
  return values.map((value) => (
    <g key={value}>
      <line className={value === 0 ? "zero" : "grid"} x1={left} x2={right} y1={y(value)} y2={y(value)} />
      <text className="tick" x={left - 6} y={y(value)} dy="0.32em" textAnchor="end">
        {text(value)}
      </text>
    </g>
  ));
}

/** Labels under the axis. Those at the ends are moved inwards rather than cut off. */
export function Labels({
  at,
  width,
  height,
}: {
  at: { x: number; text: string }[];
  width: number;
  height: number;
}) {
  return at.map(({ x, text }) => {
    const half = text.length * 3.3;
    return (
      <text
        key={x}
        className="tick"
        x={Math.min(Math.max(x, half), width - half)}
        y={height - 5}
        textAnchor="middle"
      >
        {text}
      </text>
    );
  });
}

/** Room on the left for the longest of these labels. */
export const gutter = (labels: readonly string[]) => Math.max(...labels.map((l) => l.length), 1) * 6.6 + 8;
