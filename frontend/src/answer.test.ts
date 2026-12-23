import { expect, test } from "vitest";
import { type Answer, type AnswerEvent, applyEvent, NEW_ANSWER } from "./answer";

const citation: AnswerEvent = {
  type: "citation",
  number: 1,
  document_id: "d1",
  filename: "a.pdf",
  page: 39,
  passage: 0,
  pieces: ["Total Company", "$ 1,577"],
  found: true,
};

/** Applies the events in order. Frozen, so that a change in place throws. */
function answerOf(...events: AnswerEvent[]): Answer {
  return events.reduce((answer, event) => freeze(applyEvent(answer, event)), freeze(NEW_ANSWER));
}

function freeze<T>(value: T): T {
  if (value && typeof value === "object") {
    Object.values(value).forEach(freeze);
    Object.freeze(value);
  }
  return value;
}

test("a trace is kept", () => {
  const trace = {
    question: "What was 3M's capex?",
    hits: [{ document_id: "d1", filename: "a.pdf", page: 39, vector_rank: 1, keyword_rank: null }],
    ms: { rewrite: 0, embed: 5, search: 9 },
  };
  expect(answerOf({ type: "trace", ...trace }).trace).toEqual(trace);
});

test("neighbouring tokens become one text in an open sentence", () => {
  const { sentences, state } = answerOf(
    { type: "token", text: "Capex " },
    { type: "token", text: "was" },
  );
  expect(sentences).toEqual([
    { parts: [{ type: "text", text: "Capex was" }], closed: false, noSource: false, numbers: [] },
  ]);
  expect(state).toBe("streaming");
});

test("citations and sums keep their place between the texts", () => {
  const { sentences } = answerOf(
    { type: "token", text: "It was 4.8%" },
    citation,
    { type: "sum", expression: "1,577 / 32,765" },
    { type: "token", text: "." },
  );
  expect(sentences).toHaveLength(1);
  expect(sentences[0].parts).toEqual([
    { type: "text", text: "It was 4.8%" },
    citation,
    { type: "sum", expression: "1,577 / 32,765" },
    { type: "text", text: "." },
  ]);
});

test("a sentence event closes the sentence with its problems, and the next text opens another", () => {
  const { sentences } = answerOf(
    { type: "token", text: "It was 7." },
    { type: "sentence", no_source: true, numbers: ["7"] },
    { type: "token", text: " It rose." },
  );
  expect(sentences).toEqual([
    { parts: [{ type: "text", text: "It was 7." }], closed: true, noSource: true, numbers: ["7"] },
    { parts: [{ type: "text", text: " It rose." }], closed: false, noSource: false, numbers: [] },
  ]);
});

test("done ends the answer", () => {
  const ms = { first_token: 700, total: 1900 };
  expect(answerOf({ type: "done", declined: true, ms })).toMatchObject({
    state: "done",
    declined: true,
    ms,
  });
});

test("an error keeps the text before it", () => {
  const answer = answerOf(
    { type: "token", text: "Capex" },
    { type: "error", detail: "The model isn't available.", request_id: "r1" },
  );
  expect(answer).toMatchObject({
    state: "error",
    error: "The model isn't available.",
    requestId: "r1",
  });
  expect(answer.sentences).toHaveLength(1);
});

test("nothing changes an answer that has ended", () => {
  const stopped: Answer = { ...answerOf({ type: "token", text: "Capex" }), state: "stopped" };
  expect(applyEvent(stopped, { type: "token", text: " was" })).toBe(stopped);
});

test("an event from a newer server is ignored", () => {
  const event = { type: "confidence" } as unknown as AnswerEvent;
  expect(applyEvent(NEW_ANSWER, event)).toBe(NEW_ANSWER);
});
