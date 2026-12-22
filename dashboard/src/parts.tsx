/** The pieces that every page is made of. */

import { Fragment, type MouseEvent, type ReactNode, createContext, use, useState } from "react";
import { type Body, type Query, type Question, type Schemas, address, useAnswer } from "./api";
import { ago, moment, since, span } from "./clock";
import { type Answer, type Page, merge, request } from "./feed";
import { Guard } from "./guard";
import { UNKNOWN, amount, commas, inR, result } from "./numbers";
import { useEverySecond } from "./ticker";
import { type Tone, type Verdict, judge } from "./verdict";
import * as words from "./words";

/** Is the server out of reach? The top of the page says so, and the sections need not repeat it. */
export const Lost = createContext(false);
/** Is this a replay? Its data are of another time, so their age says nothing. */
export const Replayed = createContext(false);
export const Judged = createContext<Verdict>(judge(null, { age: null, failure: null }));

// -- text ----------------------------------------------------------------------------------------

/** A sentence of the program. Commands stand between backticks and stay as they have to be typed. */
export function Said({ children }: { children: string }) {
  return children.split("`").map((part, i) => (i % 2 ? <code key={i}>{part}</code> : commas(part)));
}

const sign = (value: number | null) => (value === null ? "" : value > 0 ? "gain" : value < 0 ? "loss" : "");

/** A gain or a loss: the sign says it, the colour repeats it. */
export function Money({
  value,
  currency,
  places,
}: {
  value: number | null;
  currency: string | null;
  places?: number;
}) {
  const text = result(value, currency, places);
  return <span className={`num ${/[1-9]/.test(text) ? sign(value) : ""}`}>{text}</span>;
}

export function InR({ value, places }: { value: number | null; places?: number }) {
  const text = inR(value, places);
  return <span className={`num ${/[1-9]/.test(text) ? sign(value) : ""}`}>{text}</span>;
}

const SHAPES: Record<Tone, string> = {
  good: "M3 8.5l3.2 3.2L13 4.8",
  idle: "M3.5 8h.01M8 8h.01M12.5 8h.01",
  warn: "M8 2.2l6.3 11.3H1.7zM8 6.4v3.2M8 11.6v.01",
  bad: "M5.4 1.8h5.2l3.6 3.6v5.2l-3.6 3.6H5.4l-3.6-3.6V5.4zM8 4.9v3.6M8 11v.01",
};

/** Each state has a shape of its own, for those who cannot tell the colours apart. */
export function Mark({ tone }: { tone: Tone }) {
  return (
    <svg className={`mark ${tone}`} viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">
      <path d={SHAPES[tone]} />
    </svg>
  );
}

export function Tag({ tone, children }: { tone: Tone; children: ReactNode }) {
  return (
    <span className={`tag ${tone}`}>
      <Mark tone={tone} />
      {children}
    </span>
  );
}

/** Whose money the numbers are. It stands next to every list of results. */
export function Origin({ of }: { of: Schemas["Origin"] }) {
  const { name, meaning } = words.SOURCE[of.source];
  return (
    <p className="origin">
      <b>{name}</b>: {meaning}
      {of.currency && `. Kwoty w ${of.currency}`}
    </p>
  );
}

// -- age -----------------------------------------------------------------------------------------

/** How old the data are at this moment: as old as the server said, and the time since then. */
export function useAge<T>({ came }: Answer<T>, atServer = 0): number | null {
  return useEverySecond(() => (came ? Math.floor(atServer + since(came)) : null));
}

type Seen = Pick<Schemas["Account"], "as_of" | "age_seconds" | "stale">;

export function Age({ answer, seen }: { answer: Answer<unknown>; seen: Seen }) {
  const age = useAge(answer, seen.age_seconds);
  if (use(Replayed)) return <span className="note">{moment(seen.as_of, 0)}</span>;
  if (age === null) return null;
  return seen.stale ? <Tag tone="bad">sprzed {span(age)}</Tag> : <span className="note">{ago(age)}</span>;
}

// -- sections ------------------------------------------------------------------------------------

interface SectionProps {
  title: string;
  /** Next to the title: an age, a count, a link. */
  aside?: ReactNode;
  children: ReactNode;
}

export function Section({ title, aside, children }: SectionProps) {
  return (
    <section>
      <header className="head">
        <h2>{title}</h2>
        {aside && <div className="aside">{aside}</div>}
      </header>
      <Guard>{children}</Guard>
    </section>
  );
}

/** For lists that only the working desk fills: in a replay they would wait for ever. */
export const LEFT_OUT = "W odtwarzaniu historii ta część systemu nie pracuje.";

/** What will be here and when. A replay gets a sentence of its own where this one would be untrue. */
export function Empty({ replay = "", children }: { replay?: string; children: ReactNode }) {
  return <p className="empty">{(use(Replayed) && replay) || children}</p>;
}

/** Shows data once they are there, keeps them when a later question fails, and says so. */
export function Loaded<T>({ answer, children }: { answer: Answer<T>; children: (data: T) => ReactNode }) {
  const lost = use(Lost);
  const age = useAge(answer);
  const { data, failure } = answer;
  if (data === null) {
    if (!failure || lost)
      return <Empty>{failure ? "Brak danych: serwer nie odpowiada." : "Wczytuję…"}</Empty>;
    return <p className="failure">Nie udało się wczytać. {failure}</p>;
  }
  if (!failure || lost) return children(data);
  return (
    <>
      <p className="failure">
        Nie udało się odświeżyć, poniżej stan {ago(age ?? 0)}. {failure}
      </p>
      <div className="old">{children(data)}</div>
    </>
  );
}

/** Names and values, one under the other. A long text gets the whole width. */
export function Facts({ rows }: { rows: (readonly [string, ReactNode] | null | false)[] }) {
  return (
    <dl className="facts">
      {rows.map(
        (row) =>
          row && (
            <div
              key={row[0]}
              className={typeof row[1] === "string" && row[1].length > 45 ? "long" : undefined}
            >
              <dt>{row[0]}</dt>
              <dd>{row[1]}</dd>
            </div>
          ),
      )}
    </dl>
  );
}

export function Fold({ title, children }: { title: string; children: () => ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <details open={open} onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>{title}</summary>
      {open && children()}
    </details>
  );
}

/** A record as the program keeps it. */
export function Raw({ value }: { value: object }) {
  return <pre>{JSON.stringify(value, null, 2)}</pre>;
}

interface ChoiceProps<T extends string> {
  name: string;
  value: T;
  options: readonly (readonly [T, string])[];
  onChange: (value: T) => void;
}

export function Choice<T extends string>({ name, value, options, onChange }: ChoiceProps<T>) {
  return (
    <div className="choice" role="group" aria-label={name}>
      {options.map(([option, label]) => (
        <button key={option} type="button" aria-pressed={option === value} onClick={() => onChange(option)}>
          {label}
        </button>
      ))}
    </div>
  );
}

// -- tables --------------------------------------------------------------------------------------

export interface Column<T> {
  head: string;
  cell: (row: T) => ReactNode;
  /** Figures stand on the right, so that their digits line up. */
  figure?: boolean;
  /** Only on a wide screen. On a phone the details of the row have to say it. */
  wide?: boolean;
}

type TableProps<T> = {
  name: string;
  rows: readonly T[];
  id: (row: T) => string | number;
  /** A line between groups of rows, whenever this text changes. */
  group?: (row: T) => ReactNode;
} & (
  | { columns: readonly Column<T>[]; details: (row: T) => ReactNode }
  // a table without details has no place for what a phone hides
  | { columns: readonly (Column<T> & { wide?: undefined })[]; details?: undefined }
);

const kind = (column: Column<never>) =>
  [column.figure && "figure", column.wide && "wide"].filter(Boolean).join(" ");

/** A click that ends the marking of some text is no wish to unfold the row. One from the keyboard always is. */
const meant = (event: MouseEvent) => event.detail === 0 || getSelection()?.isCollapsed !== false;

export function Table<T>({ name, columns, rows, id, details, group }: TableProps<T>) {
  const [open, setOpen] = useState<ReadonlySet<string | number>>(new Set());
  const toggle = (key: string | number) =>
    setOpen((now) => new Set(now.has(key) ? [...now].filter((k) => k !== key) : [...now, key]));

  let last: ReactNode;
  return (
    <div className="scroll">
      <table className={details && "unfolds"}>
        <caption>{name}</caption>
        <thead>
          <tr>
            {columns.map((column) => (
              <th key={column.head} scope="col" className={kind(column as Column<never>)}>
                {column.head}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const key = id(row);
            const heading = group?.(row);
            const begins = heading !== last;
            last = heading;
            return (
              <Fragment key={key}>
                {begins && (
                  <tr className="group">
                    <th scope="colgroup" colSpan={columns.length}>
                      {heading}
                    </th>
                  </tr>
                )}
                <tr
                  className={open.has(key) ? "open" : undefined}
                  onClick={details && ((event) => meant(event) && toggle(key))}
                >
                  {columns.map((column, i) => (
                    <td key={column.head} className={kind(column as Column<never>)}>
                      {details && i === 0 ? (
                        <button type="button" className="unfold" aria-expanded={open.has(key)}>
                          {column.cell(row)}
                        </button>
                      ) : (
                        column.cell(row)
                      )}
                    </td>
                  ))}
                </tr>
                {details && open.has(key) && (
                  <tr className="details">
                    <td colSpan={columns.length}>{details(row)}</td>
                  </tr>
                )}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

// -- lists in pages ------------------------------------------------------------------------------

type Paged = Extract<Question, "/api/trades" | "/api/decisions" | "/api/alerts">;
type Row<P extends Paged> = Body<P>["rows"][number];
type Cursor<P extends Paged> = NonNullable<Body<P>["next"]>;

/** The newest rows, asked again and again, and older ones on demand. */
export function usePages<P extends Paged>(path: P, query: Query<P>, id: (row: Row<P>) => string | number) {
  const answer = useAnswer(path, query);
  const [loaded, setLoaded] = useState<{ from: unknown; page: Page<Row<P>, Cursor<P>> } | null>(null);
  const [asking, setAsking] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);

  const first = answer.data as Page<Row<P>, Cursor<P>> | null;
  let page = loaded?.page ?? null;
  if (first && loaded?.from !== first) {
    page = merge(first, page, id);
    setLoaded({ from: first, page });
  }

  async function older() {
    if (!page?.next) return;
    setAsking(true);
    setFailure(null);
    try {
      const url = address(path, { ...(query as object), before: page.next });
      const next = await request<Page<Row<P>, Cursor<P>>>(url, { signal: AbortSignal.timeout(10_000) });
      setLoaded(
        (now) => now && { ...now, page: { rows: [...now.page.rows, ...next.rows], next: next.next } },
      );
    } catch (error) {
      setFailure((error as Error).message);
    }
    setAsking(false);
  }

  const more = page?.next ? (
    <p className="more">
      <button type="button" onClick={() => void older()} disabled={asking}>
        {asking ? "Wczytuję…" : "Pokaż starsze"}
      </button>
      {failure && <span className="failure">Nie udało się. {failure}</span>}
    </p>
  ) : null;
  const rows: Row<P>[] = page?.rows ?? [];
  return { answer, rows, more };
}

export const or = (text: string | null | undefined) => text || UNKNOWN;
export const money = (currency: string | null) => (value: number | null) => amount(value, currency);
