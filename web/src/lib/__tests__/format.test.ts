import { describe, expect, it } from "vitest";
import {
  classifyDeltaPolarity,
  formatCostUsd,
  formatDurationMs,
  formatPercent,
  formatSignedDelta,
  formatTokens,
  toNumber,
} from "../format";

describe("Decimal conversion", () => {
  it.each([
    ["0.012500", 0.0125],
    ["1e-6", 0.000001],
    [12.5, 12.5],
    [0, 0],
    [null, null],
    [undefined, null],
    [" ", null],
    ["garbage", null],
    ["0x10", null],
    ["Infinity", null],
    [NaN, null],
    [Infinity, null],
  ])("converts %s to %s", (value, expected) => {
    expect(toNumber(value)).toBe(expected);
  });
});

describe("metric formatting", () => {
  it("formats percentages and keeps zero distinct from missing data", () => {
    expect(formatPercent(0.8333)).toBe("83.3%");
    expect(formatPercent(0)).toBe("0.0%");
    expect(formatPercent(null)).toBe("—");
  });

  it("formats dollar amounts without throwing away sub-cent cost", () => {
    expect(formatCostUsd("0.012500")).toBe("$0.0125");
    expect(formatCostUsd("0.000001")).toBe("$0.000001");
    expect(formatCostUsd(undefined)).toBe("—");
  });

  it("switches from milliseconds to seconds at 1000 ms", () => {
    expect(formatDurationMs(420)).toBe("420 ms");
    expect(formatDurationMs(1000)).toBe("1.00 s");
    expect(formatDurationMs(1420)).toBe("1.42 s");
  });

  it("abbreviates large token counts", () => {
    expect(formatTokens(42)).toBe("42");
    expect(formatTokens(12500)).toBe("12.5k");
    expect(formatTokens(2500000)).toBe("2.5m");
  });

  it("formats signed deltas in the metric's own units", () => {
    expect(formatSignedDelta(0.125, "percent")).toBe("+12.5 pp");
    expect(formatSignedDelta(-0.001, "cost")).toBe("−$0.001");
    expect(formatSignedDelta(-1420, "duration")).toBe("−1.42 s");
    expect(formatSignedDelta(2, "number")).toBe("+2");
    expect(formatSignedDelta(0, "number")).toBe("0");
    expect(formatSignedDelta(null, "percent")).toBe("—");
  });
});

describe("delta polarity", () => {
  it("treats a cost decrease as good and an increase as bad", () => {
    expect(classifyDeltaPolarity(-0.005, false)).toBe("good");
    expect(classifyDeltaPolarity(0.005, false)).toBe("bad");
  });

  it("treats a pass rate decrease as bad and an increase as good", () => {
    expect(classifyDeltaPolarity(-0.1, true)).toBe("bad");
    expect(classifyDeltaPolarity(0.1, true)).toBe("good");
  });

  it("keeps unavailable or zero deltas neutral", () => {
    expect(classifyDeltaPolarity(0, true)).toBe("neutral");
    expect(classifyDeltaPolarity(undefined, false)).toBe("neutral");
    expect(classifyDeltaPolarity(Infinity, true)).toBe("neutral");
  });
});
