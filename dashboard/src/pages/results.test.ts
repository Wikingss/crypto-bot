import { expect, test } from "vitest";
import { spread } from "../numbers";
import { beyondStop } from "./results";

const long = { side: 1, sl: 3586, exit: 3585.7, exit_reason: "STOP" } as const;
const short = { side: -1, sl: 3614, exit: 3614.3, exit_reason: "STOP" } as const;

test("slippage at the stop loss says how much worse than the stop loss a trade was closed", () => {
  expect(beyondStop(long)).toBeCloseTo(0.3);
  expect(beyondStop(short)).toBeCloseTo(0.3);
  expect(beyondStop({ ...long, exit: 3586.2 })).toBeCloseTo(-0.2);
  // exactly at the stop loss there is none, and no sign either
  expect(spread(beyondStop({ ...short, exit: 3614 }), 3600)).toBe("0,00");
});

test("a trade that something else has closed did not slip at its stop loss", () => {
  expect(beyondStop({ ...long, exit_reason: "TIME" })).toBeNull();
  expect(beyondStop({ ...long, sl: null })).toBeNull();
  expect(beyondStop({ ...long, exit: null })).toBeNull();
});
