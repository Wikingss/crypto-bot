import { expect, test } from "vitest";
import { byAccount, findings, years } from "./lab";

const trial = (
  verdict: "REJECTED" | "EXPERIMENT" | "APPROVED",
  start = "2010-01-04",
  end = "2023-12-29",
  held: string | null = "2026-11-13",
) => ({
  verdict,
  research: { start, end },
  holdout: held === null ? null : { start: "2024-01-02", end: held },
});
const plain = (text: string) => text.replaceAll("\u00a0", " ");

test("a study is summed up by the verdicts on its ideas, not by the tests that its method has passed", () => {
  const { proven, period } = findings([
    trial("REJECTED"),
    trial("EXPERIMENT", "2012-05-01"),
    trial("REJECTED"),
  ]);
  expect(plain(proven)).toBe("Żaden z 3 zbadanych pomysłów nie przeszedł wszystkich testów.");
  expect(period).toBe("od 2010 do 2026");
  expect(plain(findings([trial("APPROVED"), trial("EXPERIMENT")]).proven)).toBe(
    "Pomysły, które przeszły wszystkie testy: 1 z 2.",
  );
});

test("without the sealed data a study ends where its research ends", () => {
  expect(findings([trial("REJECTED", "2010-01-04", "2023-12-29", null)]).period).toBe("od 2010 do 2023");
});

test("what an account would have done stands side by side for every period, and none is left out", () => {
  const account = (balance: number, risk_per_trade: number, period: string) => ({
    balance,
    contract: "1 oz",
    risk_per_trade,
    period,
  });
  const [early, late] = ["2010-01 do 2023-12", "2024-01 do 2026-11"] as const;
  const [small, bold, lone] = [
    account(1000, 0.0025, early),
    account(1000, 0.01, early),
    account(500, 0.01, late),
  ];
  const [smallLate, boldLate] = [account(1000, 0.0025, late), account(1000, 0.01, late)];
  const { periods, accounts } = byAccount([small, bold, smallLate, boldLate, lone]);
  expect(periods).toEqual([early, late]);
  expect(accounts.map((a) => a.cases)).toEqual([
    [small, smallLate],
    [bold, boldLate],
    // a period that was not counted is a gap, and nothing moves into its place
    [undefined, lone],
  ]);
  expect(accounts.map((a) => a.of.balance)).toEqual([1000, 1000, 500]);
  expect(years(early)).toBe("2010–\u20602023");
});
