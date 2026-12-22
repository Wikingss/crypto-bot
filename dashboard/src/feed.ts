/** Questions to the API, repeated for as long as somebody looks at the answer. */

import { type Arrival, arrival, since } from "./clock";

const GIVE_UP_MS = 10_000;
/** Seconds after a failure until the question is asked again, however rarely it is asked otherwise. */
const AGAIN = 5;

/** The server's own words about why it did not do what it was asked. */
export class Refusal extends Error {}

/** Ask once. Every error that this throws has a message ready for the owner. */
export async function request<T>(url: string, init: RequestInit): Promise<T> {
  let body: unknown;
  let ok = false;
  try {
    const response = await fetch(url, init);
    ok = response.ok;
    body = await response.json();
  } catch (error) {
    if (!(error instanceof SyntaxError)) throw new Error("Serwer nie odpowiada.");
  }
  // anything between the phone and the server may answer instead of it, such as the login page of a hotel
  if (typeof body === "object" && body !== null && "now" in body) {
    if (ok) return body as T;
    if ("error" in body) throw new Refusal(String(body.error));
  }
  throw new Error("Serwer odpowiedział w niezrozumiały sposób. Możliwe, że to nie on.");
}

/** What is known: a question that fails later does not take the last good answer away. */
export interface Answer<T> {
  data: T | null;
  /** When `data` came. */
  came: Arrival | null;
  /** Why the last question got no answer; null when it did. */
  failure: string | null;
}

export class Feed<T> {
  answer: Answer<T> = { data: null, came: null, failure: null };
  readonly #listeners = new Set<() => void>();
  #timer: ReturnType<typeof setTimeout> | undefined;
  #question: AbortController | null = null;

  constructor(
    readonly url: string,
    /** Pause between an answer and the next question. */
    readonly seconds: number,
  ) {}

  subscribe = (listener: () => void): (() => void) => {
    this.#listeners.add(listener);
    if (this.#listeners.size === 1) {
      document.addEventListener("visibilitychange", this.#look);
      this.#look();
    }
    return () => {
      this.#listeners.delete(listener);
      if (this.#listeners.size > 0) return;
      document.removeEventListener("visibilitychange", this.#look);
      clearTimeout(this.#timer);
    };
  };

  /** Ask now, whatever was planned. */
  refresh = async (): Promise<void> => {
    clearTimeout(this.#timer);
    this.#question?.abort();
    const question = (this.#question = new AbortController());
    const patience = setTimeout(() => question.abort(), GIVE_UP_MS);
    let answer: Answer<T>;
    try {
      const data = await request<T>(this.url, { signal: question.signal });
      answer = { data, came: arrival(), failure: null };
    } catch (error) {
      answer = { ...this.answer, failure: (error as Error).message };
    }
    clearTimeout(patience);
    if (this.#question !== question) return;
    this.#question = null;
    this.answer = answer;
    this.#plan(answer.failure === null ? this.seconds : Math.min(this.seconds, AGAIN));
    for (const listener of this.#listeners) listener();
  };

  /** The page was opened, hidden or shown again. */
  #look = (): void => {
    clearTimeout(this.#timer);
    if (document.hidden) return;
    const { came } = this.answer;
    const left = came && !this.#question ? this.seconds - since(came) : 0;
    if (left > 0) this.#plan(left);
    else void this.refresh();
  };

  #plan(seconds: number): void {
    if (this.#listeners.size > 0 && !document.hidden) this.#timer = setTimeout(this.refresh, seconds * 1000);
  }
}

export interface Page<R, C> {
  /** Newest first. */
  rows: R[];
  /** Where the next older page begins; null after the last one. */
  next: C | null;
}

/** The first page as it is now, followed by the older rows that were loaded before. */
export function merge<R, C>(
  first: Page<R, C>,
  loaded: Page<R, C> | null,
  id: (row: R) => unknown,
): Page<R, C> {
  const known = new Set(loaded?.rows.map(id));
  // nothing in common: rows are missing in between, and a list with a hole would lie
  if (!loaded || !first.rows.some((row) => known.has(id(row)))) return first;
  const fresh = new Set(first.rows.map(id));
  const older = loaded.rows.filter((row) => !fresh.has(id(row)));
  return older.length > 0 ? { rows: [...first.rows, ...older], next: loaded.next } : first;
}
