import { expect, test } from "vitest";
import {
  amount,
  commas,
  chance,
  count,
  inR,
  lots,
  plural,
  price,
  priceDigits,
  result,
  share,
  spread,
} from "./numbers";

/** Spaces inside a number must not break the line, but they make the expectations unreadable. */
const plain = (text: string) => text.replaceAll("\u00a0", " ");

test("a result always shows its sign, and zero has none", () => {
  expect(plain(result(12.4, "USD"))).toBe("+12,40 USD");
  expect(plain(result(-3.1, "USD"))).toBe("−3,10 USD");
  expect(plain(result(0, "USD"))).toBe("0,00 USD");
  // what rounds to zero is zero: neither a gain nor a loss
  expect(plain(result(-0.004, "USD"))).toBe("0,00 USD");
  expect(plain(result(1234567.891, "PLN"))).toBe("+1 234 567,89 PLN");
});

test("an unknown currency is left out and not guessed", () => {
  expect(plain(result(5, null))).toBe("+5,00");
  expect(plain(amount(5, null))).toBe("5,00");
});

test("thousands are separated from the first thousand on", () => {
  expect(plain(amount(1000, "USD"))).toBe("1 000,00 USD");
  expect(count(1234)).toBe("1\u00a0234");
});

test("what is not known is shown as missing and never as zero", () => {
  for (const text of [
    result(null, "USD"),
    amount(null, "USD"),
    inR(null),
    share(null),
    price(null, 2),
    chance(null),
  ])
    expect(text).toBe("—");
});

test("results in R", () => {
  expect(plain(inR(0.756))).toBe("+0,76 R");
  expect(plain(inR(-1))).toBe("−1,00 R");
  // averages of the lab are so small that two places would hide them
  expect(plain(inR(0.0413, 3))).toBe("+0,041 R");
});

test("shares", () => {
  expect(share(0.4123)).toBe("41,2%");
  expect(share(0.02, { signed: true })).toBe("+2,0%");
  expect(share(-0.0061, { signed: true })).toBe("−0,6%");
});

test("a chance is never rounded to certainty", () => {
  expect(plain(chance(0.0000777))).toBe("poniżej 0,1%");
  expect(plain(chance(0.99996))).toBe("ponad 99,9%");
  expect(chance(0)).toBe("0%");
  expect(chance(1)).toBe("100%");
  expect(chance(0.0468)).toBe("4,7%");
});

test("a price has as many places as its market needs", () => {
  expect(plain(price(3600.1, priceDigits(3600.1)))).toBe("3 600,10");
  expect(price(1.08431, priceDigits(1.08431))).toBe("1,08431");
  expect(price(157.342, priceDigits(157.342))).toBe("157,342");
  // the spread of a pair in the fifth place, and one of gold with a tenth of a cent
  expect(spread(0.00012, 1.08431)).toBe("0,00012");
  expect(spread(0.3, 3600.1)).toBe("0,30");
  expect(spread(null, 3600.1)).toBe("—");
});

test("lots keep the places that are used", () => {
  expect(lots(0.01)).toBe("0,01");
  expect(lots(0.001)).toBe("0,001");
  expect(lots(12)).toBe("12,00");
});

test("Polish plural forms", () => {
  const sessions = (n: number) => plain(plural(n, "sesja", "sesje", "sesji"));
  expect([1, 2, 5, 12, 22, 25, 0, 101].map(sessions)).toEqual([
    "1 sesja",
    "2 sesje",
    "5 sesji",
    "12 sesji",
    "22 sesje",
    "25 sesji",
    "0 sesji",
    "101 sesji",
  ]);
});

test("numbers inside the sentences of the program are written the Polish way", () => {
  expect(commas("Pewność, że reguła zarabia: 99.4%, wymagane 90%.")).toBe(
    "Pewność, że reguła zarabia: 99,4%, wymagane 90%.",
  );
  expect(commas("notowanie 7105.2 / 7105.6 sprzed 0 s, średnio +0.0045 R.")).toBe(
    "notowanie 7105,2 / 7105,6 sprzed 0 s, średnio +0,0045 R.",
  );
  // dates, versions and names are no numbers
  expect(commas("dnia 16.12.2018, wersja 5.0.37, US500.pro, 10.5a")).toBe(
    "dnia 16.12.2018, wersja 5.0.37, US500.pro, 10,5a",
  );
});
