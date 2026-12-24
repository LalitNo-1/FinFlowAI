import { duration, humanize, maskToken, money, pct } from "@/lib/utils";

describe("formatting utils", () => {
  it("formats decimal-string money without float drift", () => {
    expect(money("890.00")).toBe("$890.00");
    expect(money("1265.49")).toBe("$1,265.49");
    expect(money(null)).toBe("—");
  });
  it("formats percentages and durations", () => {
    expect(pct("0.60")).toBe("60%");
    expect(duration(420)).toBe("420 ms");
    expect(duration(1500)).toBe("1.5 s");
    expect(duration(90_000)).toBe("1.5 min");
    expect(duration(18_391_900)).toBe("5.1 h");
  });
  it("humanizes enum values", () => {
    expect(humanize("NEEDS_FURTHER_INVESTIGATION")).toBe("Needs further investigation");
  });
  it("masks long account tokens", () => {
    expect(maskToken("tok_acct_1234567890abcdef")).toBe("tok_acct…cdef");
    expect(maskToken("short")).toBe("short");
  });
});
