import { describe, expect, it } from "vitest";
import { FALLBACK_TITLE, generateTitle } from "../lib/title";

describe("generateTitle", () => {
  it("uses the first question, trimmed and capitalised", () => {
    expect(generateTitle("  where is my order?  ")).toBe("Where is my order");
  });

  it("drops a leading greeting", () => {
    expect(generateTitle("Hi there, I want to return my dress")).toBe("I want to return my dress");
    expect(generateTitle("hello! can I cancel ORD-100005")).toBe("Can I cancel ORD-100005");
  });

  it("cuts long questions at a word boundary with an ellipsis", () => {
    const title = generateTitle(
      "My package was marked as delivered yesterday afternoon but I never received it at my front door",
    );
    expect(title.length).toBeLessThanOrEqual(49);
    expect(title.endsWith("…")).toBe(true);
    expect(title).toBe("My package was marked as delivered yesterday…");
  });

  it("collapses whitespace and newlines", () => {
    expect(generateTitle("refund\n\n   status")).toBe("Refund status");
  });

  it("falls back when there is nothing left", () => {
    expect(generateTitle("hi!")).toBe(FALLBACK_TITLE);
    expect(generateTitle("   ")).toBe(FALLBACK_TITLE);
  });
});
