import { expect, it } from "vitest";
import { initialRange, number } from "./data";
it("leaves equal comparison history for odd-length coverage", () => {
  expect(initialRange({ start: "2026-01-01", end: "2026-01-10" })).toEqual({
    start: "2026-01-06",
    end: "2026-01-10",
  });
});
it("shows missing values distinctly from zero", () => {
  expect(number(null)).toBe("—");
  expect(number(0)).toBe("0");
});
