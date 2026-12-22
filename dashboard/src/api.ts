/** The questions the panel asks and the shape of the answers, both taken from the API's own schema. */

import { useSyncExternalStore } from "react";
import type { components, operations, paths } from "./api.gen";
import { type Answer, Feed } from "./feed";

export type Schemas = components["schemas"];

type Answered<P extends keyof paths> = paths[P]["get"] extends infer O
  ? O extends operations[keyof operations]
    ? O["responses"][200]["content"]["application/json"]
    : never
  : never;

type Asked<P extends keyof paths> = paths[P]["get"] extends infer O
  ? O extends { parameters: { query?: infer Q } }
    ? NonNullable<Q>
    : never
  : never;

export type Question = Exclude<
  { [P in keyof paths]: Answered<P> extends never ? never : P }[keyof paths],
  never
>;
export type Body<P extends Question> = Answered<P>;
export type Query<P extends Question> = Asked<P>;

/** What changes from one moment to the next is asked every 5 seconds, all else once a minute. */
const OFTEN: readonly string[] = ["/api/overview", "/api/positions"];

const feeds = new Map<string, Feed<unknown>>();

/** Relative, so that the panel also works when a proxy serves it under a longer address. */
export function address(path: string, query: object = {}): string {
  const given = Object.entries(query).filter(([, value]) => value != null);
  const text = new URLSearchParams(given.map(([name, value]) => [name, String(value)])).toString();
  return path.slice(1) + (text && `?${text}`);
}

/** One feed for every address, so the last answer is still there when a page is opened again. */
export function feed<P extends Question>(path: P, query?: Query<P>): Feed<Body<P>> {
  const url = address(path, query);
  let found = feeds.get(url);
  if (!found) feeds.set(url, (found = new Feed<unknown>(url, OFTEN.includes(path) ? 5 : 60)));
  return found as Feed<Body<P>>;
}

export function useAnswer<P extends Question>(path: P, query?: Query<P>): Answer<Body<P>> {
  const source = feed(path, query);
  return useSyncExternalStore(source.subscribe, () => source.answer);
}
