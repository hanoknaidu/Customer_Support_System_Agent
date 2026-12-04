import { describe, expect, it } from "vitest";
import type { ModelOption } from "../api/chatClient";
import { pickModel } from "../state/useModels";

const m = (id: string, available = true, isDefault = false): ModelOption => ({
  id,
  label: id,
  provider: id.startsWith("gpt") ? "openai" : "anthropic",
  available,
  isDefault,
});

const models = [m("claude-sonnet-5-5", true, true), m("claude-haiku-5-5"), m("gpt-6-luna", false)];

describe("pickModel", () => {
  it("keeps the saved choice when the server still offers it", () => {
    expect(pickModel(models, "claude-haiku-5-5")).toBe("claude-haiku-5-5");
  });

  it("falls back to the server default when nothing is saved", () => {
    expect(pickModel(models, null)).toBe("claude-sonnet-5-5");
  });

  it("never picks a saved model that has lost its key or was removed", () => {
    expect(pickModel(models, "gpt-6-luna")).toBe("claude-sonnet-5-5");
    expect(pickModel(models, "claude-opus-4")).toBe("claude-sonnet-5-5");
  });

  it("uses the first available model when the default is unavailable", () => {
    expect(pickModel([m("gpt-6-luna", false, true), m("claude-haiku-5-5")], null)).toBe("claude-haiku-5-5");
  });

  it("returns nothing when no model can run, so the request omits it", () => {
    expect(pickModel([m("gpt-6-luna", false)], null)).toBeUndefined();
    expect(pickModel([], "claude-sonnet-5-5")).toBeUndefined();
  });
});
