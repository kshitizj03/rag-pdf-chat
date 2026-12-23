import type { Box } from "./api";

export type Hit = {
  document_id: string;
  filename: string;
  page: number;
  vector_rank: number | null;
  keyword_rank: number | null;
};

export type Trace = {
  question: string;
  hits: Hit[];
  ms: { rewrite: number; embed: number; search: number };
};

export type Citation = {
  number: number;
  document_id: string | null;
  filename: string | null;
  page: number | null;
  /** The number of the quoted passage on its page, from 0. */
  passage: number | null;
  pieces: string[];
  found: boolean;
  /** Of a recorded answer: its page and places, which need no server. */
  recorded?: { image: string; boxes: Box[] };
};

type Times = { first_token: number; total: number };

/** What the server sends, with the event's name as `type`. */
export type AnswerEvent =
  | ({ type: "trace" } & Trace)
  | { type: "token"; text: string }
  | ({ type: "citation" } & Citation)
  | { type: "sum"; expression: string }
  | { type: "sentence"; no_source: boolean; numbers: string[] }
  | { type: "done"; declined: boolean; ms: Times }
  | { type: "error"; detail: string; request_id: string | null };

export type Part =
  | { type: "text"; text: string }
  | ({ type: "citation" } & Citation)
  | { type: "sum"; expression: string };

export type Sentence = {
  parts: Part[];
  /** The server has checked it. Until then its problems aren't known. */
  closed: boolean;
  noSource: boolean;
  /** Numbers as written in the text that no source supports. */
  numbers: string[];
};

export type Answer = {
  sentences: Sentence[];
  trace?: Trace;
  /** "stopped" is set by the screen, when the visitor ends the answer. */
  state: "streaming" | "done" | "stopped" | "error";
  declined: boolean;
  ms?: Times;
  error?: string;
  requestId?: string;
};

export const NEW_ANSWER: Answer = { sentences: [], state: "streaming", declined: false };

/** The answer with one more event. An answer that has ended doesn't change. */
export function applyEvent(answer: Answer, event: AnswerEvent): Answer {
  if (answer.state !== "streaming") return answer;
  switch (event.type) {
    case "trace": {
      const { type: _, ...trace } = event;
      return { ...answer, trace };
    }
    case "token":
      return changeLast(answer, (sentence) => ({
        ...sentence,
        parts: addText(sentence.parts, event.text),
      }));
    case "citation":
    case "sum":
      return changeLast(answer, (sentence) => ({ ...sentence, parts: [...sentence.parts, event] }));
    case "sentence":
      return changeLast(answer, (sentence) => ({
        ...sentence,
        closed: true,
        noSource: event.no_source,
        numbers: event.numbers,
      }));
    case "done":
      return { ...answer, state: "done", declined: event.declined, ms: event.ms };
    case "error":
      return {
        ...answer,
        state: "error",
        error: event.detail,
        requestId: event.request_id ?? undefined,
      };
    default:
      return answer; // from a newer server
  }
}

/** The first quote whose page can be opened with its words highlighted. */
export const firstFound = ({ sentences }: Answer): Citation | undefined =>
  sentences
    .flatMap(({ parts }) => parts)
    .find((part) => part.type === "citation" && part.found && part.document_id !== null) as
    | Citation
    | undefined;

/** Changes the open sentence, which is always the last one, or a new one. */
function changeLast(answer: Answer, change: (sentence: Sentence) => Sentence): Answer {
  const last = answer.sentences.at(-1);
  const open = last && !last.closed;
  return {
    ...answer,
    sentences: [
      ...(open ? answer.sentences.slice(0, -1) : answer.sentences),
      change(open ? last : { parts: [], closed: false, noSource: false, numbers: [] }),
    ],
  };
}

function addText(parts: Part[], text: string): Part[] {
  const last = parts.at(-1);
  return last?.type === "text"
    ? [...parts.slice(0, -1), { type: "text", text: last.text + text }]
    : [...parts, { type: "text", text }];
}
