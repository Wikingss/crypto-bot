/** Numbers as text. Results always carry a sign; what is unknown is a dash and never a zero. */

export const UNKNOWN = "—";
const SPACE = "\u00a0";

/** Something the API may not know. */
type Maybe = number | null | undefined;

const formats = new Map<string, Intl.NumberFormat>();

function decimal(value: number, places: number, most = places): string {
  const key = `${places}/${most}`;
  let format = formats.get(key);
  if (!format) {
    // Polish leaves four-digit numbers ungrouped; in a column they would not line up with longer ones
    const options = {
      minimumFractionDigits: places,
      maximumFractionDigits: most,
      useGrouping: "always",
    } as const;
    formats.set(key, (format = new Intl.NumberFormat("pl-PL", options)));
  }
  return format.format(Math.abs(value));
}

function withSign(value: number, places: number, signed: boolean): string {
  const text = decimal(value, places);
  if (!/[1-9]/.test(text)) return text; // it rounds to zero, and zero has no sign
  return (value < 0 ? "−" : signed ? "+" : "") + text;
}

const unit = (text: string, name: string | null) => (name ? text + SPACE + name : text);

/** A gain or a loss. */
export function result(value: Maybe, currency: string | null, places = 2): string {
  return value == null ? UNKNOWN : unit(withSign(value, places, true), currency);
}

/** Money that is neither: a balance, a limit, a cost. */
export function amount(value: Maybe, currency: string | null, places = 2): string {
  return value == null ? UNKNOWN : unit(withSign(value, places, false), currency);
}

export function inR(value: Maybe, places = 2): string {
  return result(value, "R", places);
}

export function share(value: Maybe, { signed = false, places = 1 } = {}): string {
  return value == null ? UNKNOWN : `${withSign(value * 100, places, signed)}%`;
}

/** A probability from 0 to 1. Rounding must not turn "almost" into "never" or "always". */
export function chance(value: Maybe): string {
  if (value == null) return UNKNOWN;
  if (value === 0 || value === 1) return `${value * 100}%`;
  if (value < 0.001) return `poniżej${SPACE}0,1%`;
  if (value > 0.999) return `ponad${SPACE}99,9%`;
  return share(value);
}

export function number(value: Maybe, places: number): string {
  return value == null ? UNKNOWN : withSign(value, places, false);
}

export function count(value: Maybe): string {
  return number(value, 0);
}

/** Decimal places by the size of a price: 1.08431, 157.342, 3600.10. The API sends no digits. */
export function priceDigits(value: number): number {
  const size = Math.abs(value);
  return size < 10 ? 5 : size < 1000 ? 3 : 2;
}

export function price(value: Maybe, places: number): string {
  return number(value, places);
}

/** A difference of two prices, with the places of the price it belongs to. */
export function spread(value: Maybe, of: number | null): string {
  return value == null ? UNKNOWN : number(value, priceDigits(of ?? value));
}

export function lots(value: Maybe): string {
  return value == null ? UNKNOWN : decimal(value, 2, 4);
}

/** The head of a column of money, so that its figures can do without the currency. */
export const inCurrency = (head: string, currency: string | null) =>
  currency ? `${head} w${SPACE}${currency}` : head;

/** Sentences of the program carry numbers as programs write them: 0.5 becomes 0,5, but 1.2.3 stays. */
export function commas(text: string): string {
  return text.replace(/(?<![\d.])(\d+)\.(\d+)(?![\d.]*\d)/g, "$1,$2");
}

/** `one` for 1, `few` for 2–4, 22–24 and so on, `many` for the rest. */
export function plural(n: number, one: string, few: string, many: string): string {
  const rule = new Intl.PluralRules("pl-PL").select(n);
  return count(n) + SPACE + (rule === "one" ? one : rule === "few" ? few : many);
}
