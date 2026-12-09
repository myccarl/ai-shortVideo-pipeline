import { describe, expect, it } from "vitest";
import { formatTime, parseIsoDate } from "@/utils/time";

describe("utils/time formatTime", () => {
  it("parses ISO strings with +00:00 / +08:00 timezone offsets without producing Invalid Date", () => {
    const pgIso = "2026-12-09T02:28:59.383902+00:00";
    const parsed = parseIsoDate(pgIso);
    expect(parsed).not.toBeNull();
    expect(parsed!.toISOString()).toBe("2026-12-09T02:28:59.383Z");

    const t = formatTime(pgIso);
    expect(t).toMatch(/^\d{2}:\d{2}:\d{2}$/);
    expect(t).not.toContain("Invalid");

    const dt = formatTime(pgIso, { includeDate: true });
    expect(dt.length).toBeGreaterThan(8);
    expect(dt).not.toContain("Invalid");

    const parsedPlus8 = parseIsoDate("2026-12-09T10:28:59+08:00");
    expect(parsedPlus8?.toISOString()).toBe("2026-12-09T02:28:59.000Z");
  });

  it("parses ISO strings ending with Z", () => {
    const parsed = parseIsoDate("2026-12-09T02:28:59Z");
    expect(parsed?.toISOString()).toBe("2026-12-09T02:28:59.000Z");
    expect(formatTime("2026-12-09T02:28:59Z")).toMatch(/^\d{2}:\d{2}:\d{2}$/);
  });

  it("parses naive ISO strings without timezone as UTC", () => {
    const parsed = parseIsoDate("2026-12-09T02:28:59");
    expect(parsed?.toISOString()).toBe("2026-12-09T02:28:59.000Z");

    const parsedSpace = parseIsoDate("2026-12-09 02:28:59");
    expect(parsedSpace?.toISOString()).toBe("2026-12-09T02:28:59.000Z");
    expect(formatTime("2026-12-09T02:28:59")).toMatch(/^\d{2}:\d{2}:\d{2}$/);
  });

  it("returns empty string for empty or invalid input", () => {
    expect(formatTime("")).toBe("");
    expect(formatTime(null)).toBe("");
    expect(formatTime(undefined)).toBe("");
    expect(formatTime("not-a-date")).toBe("");
  });
});
