import { expect, test, vi } from "vitest";
import { type AnswerEvent, applyEvent, NEW_ANSWER } from "./answer";
import { readEvents } from "./stream";

const EVENTS: AnswerEvent[] = [
  { type: "token", text: "Café\n\ncost €5 😀" },
  { type: "sentence", no_source: true, numbers: ["5"] },
  { type: "done", declined: false, ms: { first_token: 1, total: 2 } },
];

function encode(events: AnswerEvent[], newline = "\n"): Uint8Array {
  const text = events.map(({ type, ...data }) =>
    [`event: ${type}`, `data: ${JSON.stringify(data)}`, "", ""].join(newline),
  );
  return new TextEncoder().encode(text.join(""));
}

function body(...chunks: Uint8Array[]): ReadableStream<Uint8Array> {
  return new ReadableStream({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(chunk);
      controller.close();
    },
  });
}

async function read(stream: ReadableStream<Uint8Array>): Promise<AnswerEvent[]> {
  const events = [];
  for await (const event of readEvents(stream)) events.push(event);
  return events;
}

test.each([
  ["\\n", "\n"],
  ["\\r\\n", "\r\n"],
])("events split at every possible byte, lines ending in %s", async (_, newline) => {
  const bytes = encode(EVENTS, newline);
  for (let i = 0; i <= bytes.length; i++) {
    expect(await read(body(bytes.slice(0, i), bytes.slice(i)))).toEqual(EVENTS);
  }
});

test("one byte at a time, so every character is split", async () => {
  const bytes = Array.from(encode(EVENTS), (byte) => Uint8Array.of(byte));
  expect(await read(body(...bytes))).toEqual(EVENTS);
});

test("an event arrives before the stream ends", async () => {
  const open = new ReadableStream<Uint8Array>({
    start: (controller) => controller.enqueue(encode(EVENTS.slice(0, 1))),
  });
  expect((await readEvents(open).next()).value).toEqual(EVENTS[0]);
});

test("keep-alive comments are skipped", async () => {
  const comment = new TextEncoder().encode(": ping\n\n");
  expect(await read(body(comment, encode(EVENTS)))).toEqual(EVENTS);
});

test("several data lines belong to one event", async () => {
  const [, ...others] = EVENTS;
  const lines = new TextEncoder().encode('event: token\ndata: {"text":\ndata: "a"}\n\n');
  expect(await read(body(lines, encode(others)))).toEqual([
    { type: "token", text: "a" },
    ...others,
  ]);
});

test("a stream that ends without done is an error, and keeps its text", async () => {
  const cut = encode(EVENTS).slice(0, encode(EVENTS.slice(0, 2)).length + 20);
  const answer = (await read(body(cut))).reduce(applyEvent, NEW_ANSWER);
  expect(answer.state).toBe("error");
  expect(answer.error).toBe("The connection was lost before the answer was complete.");
  expect(answer.sentences).toHaveLength(1);
});

test("a connection that breaks is an error too", async () => {
  let sent = false;
  const broken = new ReadableStream<Uint8Array>({
    pull(controller) {
      if (sent) controller.error(new TypeError("network error"));
      else controller.enqueue(encode(EVENTS.slice(0, 1)));
      sent = true;
    },
  });
  const events = await read(broken);
  expect(events.map((event) => event.type)).toEqual(["token", "error"]);
});

test("nothing is added after an error from the server", async () => {
  const error: AnswerEvent = { type: "error", detail: "No.", request_id: "r1" };
  expect(await read(body(encode([error])))).toEqual([error]);
});

test("stopping is not a lost connection", async () => {
  const aborted = new ReadableStream<Uint8Array>({
    start: (controller) => controller.error(new DOMException("Stopped.", "AbortError")),
  });
  await expect(read(aborted)).rejects.toThrow("Stopped.");
});

test("leaving the loop closes the connection", async () => {
  const cancel = vi.fn();
  const open = new ReadableStream<Uint8Array>({
    start: (controller) => controller.enqueue(encode(EVENTS.slice(0, 1))),
    cancel,
  });
  for await (const _ of readEvents(open)) break;
  expect(cancel).toHaveBeenCalledOnce();
});
