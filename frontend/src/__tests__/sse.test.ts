import { describe, expect, it } from "vitest";
import { readSse, SseParser } from "../api/sse";

function body(chunks: string[]): ReadableStream<Uint8Array> {
  const enc = new TextEncoder();
  return new ReadableStream({
    start(controller) {
      chunks.forEach((c) => controller.enqueue(enc.encode(c)));
      controller.close();
    },
  });
}

describe("SseParser", () => {
  it("reassembles events split across chunks and skips keep-alive comments", () => {
    const p = new SseParser();
    expect(p.push('event: accepted\ndata: {"a"')).toEqual([]);
    expect(p.push(':1}\n\n: keep-alive\n\nevent: done\r\ndata: {}\r\n\r\n')).toEqual([
      { event: "accepted", data: '{"a":1}' },
      { event: "done", data: "{}" },
    ]);
  });

  it("joins multi-line data and defaults the event name", () => {
    expect(new SseParser().push("data: one\ndata: two\n\n")).toEqual([{ event: "message", data: "one\ntwo" }]);
  });
});

describe("readSse", () => {
  it("yields events as the body streams, including a final event without a blank line", async () => {
    const events = [];
    for await (const e of readSse(body(["event: a\ndata: 1\n", "\nevent: b\ndata: 2"]))) events.push(e);
    expect(events).toEqual([
      { event: "a", data: "1" },
      { event: "b", data: "2" },
    ]);
  });
});
