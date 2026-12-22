import { expect, test } from "vitest";
import type { Schemas } from "./api";
import { alert } from "./words";

const entry = (payload: Record<string, unknown>, text = "raw"): Schemas["Alert"] => ({
  id: 1,
  time: "2027-01-05T15:00:00Z",
  severity: "warning",
  kind: "control",
  actor: "cli",
  ref: String(payload.key),
  text,
  payload: payload as Schemas["Alert"]["payload"],
});

test("a switch is told in words, with the reason of the person who moved it", () => {
  expect(alert(entry({ key: "kill", value: "on", reason: "dziwny spread" }))).toBe(
    "Handel zatrzymany wyłącznikiem: dziwny spread",
  );
  expect(alert(entry({ key: "experiments", value: "off", reason: "" }))).toBe(
    "Strategie na próbę wyłączone na rachunku demo",
  );
});

test("the mark of an account is not shown, only what has happened", () => {
  expect(alert(entry({ key: "demo-account", value: "3ab1c2d4e5f60718", reason: "po kontroli, ***45" }))).toBe(
    "Zlecenia dozwolone na tym jednym rachunku: po kontroli, ***45",
  );
  expect(alert(entry({ key: "try-order", value: "3ab1c2d4e5f60718", reason: "GOLD: wszystko dziala" }))).toBe(
    "Próba zlecenia: GOLD: wszystko dziala",
  );
  const reason = "symulacja zaczyna z 1000.00 USD, tyle ma rachunek demo";
  expect(alert(entry({ key: "paper:3ab1c2d4e5f60718", value: "1000.0", reason }))).toBe(
    "Pieniądze symulacji: symulacja zaczyna z 1000,00 USD, tyle ma rachunek demo",
  );
});

test("a switch that this page does not know is shown as it is", () => {
  const unknown = entry({ key: "nowy", value: "1", reason: "" }, "key: nowy, value: 1");
  expect(alert(unknown)).toBe("key: nowy, value: 1");
});
