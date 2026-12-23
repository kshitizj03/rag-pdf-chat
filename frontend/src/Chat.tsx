import {
  type Dispatch,
  type KeyboardEvent,
  type SetStateAction,
  useEffect,
  useRef,
  useState,
} from "react";
import {
  type Answer,
  applyEvent,
  type Citation,
  NEW_ANSWER,
  type Part,
  type Sentence,
  type Trace,
} from "./answer";
import { ApiError, ask, type Document } from "./api";
import { describe, progress } from "./Documents";

const HISTORY_TURNS = 3;
const MAX_QUESTION = 500;

export type Asked = { question: string; answer: Answer };

type Citing = {
  /** The citation whose page is open. */
  opened: Citation | undefined;
  onOpen: (citation: Citation, opener: HTMLElement) => void;
};

type Props = Citing & {
  documents: Document[];
  unticked: ReadonlySet<string>;
  asked: Asked[];
  onAsked: Dispatch<SetStateAction<Asked[]>>;
  /** A filing in the list doesn't exist any more. */
  onGone: () => void;
};

export function Chat({ documents, unticked, asked, onAsked, onGone, ...citing }: Props) {
  const [draft, setDraft] = useState("");
  const [error, setError] = useState("");
  const running = useRef<AbortController>(null);
  useEffect(() => () => running.current?.abort(), []);

  const searched = documents.filter(({ id, status }) => status === "ready" && !unticked.has(id));
  // on a phone the list with its progress is out of sight
  const reading =
    !documents.some(({ status }) => status === "ready") &&
    documents.find(({ status }) => status !== "failed");
  const last = asked.at(-1)?.answer;
  const streaming = last?.state === "streaming";

  function changeAnswer(change: (answer: Answer) => Answer) {
    onAsked((asked) => [
      ...asked.slice(0, -1),
      ...asked.slice(-1).map((turn) => ({ ...turn, answer: change(turn.answer) })),
    ]);
  }

  async function submit() {
    const question = draft.trim();
    if (!question || streaming || searched.length === 0) return;
    const controller = new AbortController();
    running.current = controller;
    const { signal } = controller;
    setDraft("");
    setError("");
    onAsked([...asked, { question, answer: NEW_ANSWER }]);
    try {
      const events = ask({
        question,
        history: asked
          .map(({ question, answer }) => ({ question, answer: textOf(answer) }))
          .filter(({ answer }) => answer)
          .slice(-HISTORY_TURNS),
        documentIds: searched.map(({ id }) => id),
        signal,
      });
      for await (const event of events) {
        if (signal.aborted) return; // by now the last answer may be another one
        changeAnswer((answer) => applyEvent(answer, event));
      }
    } catch (error) {
      if (signal.aborted) return;
      onAsked(asked);
      setDraft((draft) => draft || question);
      if (error instanceof ApiError && error.status === 404) {
        setError("A ticked filing is no longer available. Ask again to search the others.");
        onGone();
      } else {
        setError(describe(error));
      }
    }
  }

  function stop() {
    running.current?.abort();
    changeAnswer((answer) => ({ ...answer, state: "stopped" }));
  }

  function onKeyDown(event: KeyboardEvent) {
    if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
    event.preventDefault();
    submit();
  }

  return (
    <>
      <div className="min-h-0 grow overflow-y-auto px-4 wide:px-8">
        <div className="mx-auto h-full max-w-[42rem]">
          {asked.length === 0 && documents.length > 0 && (
            <p className="max-w-[32rem] pt-6 text-lg text-pretty text-soft [overflow-wrap:anywhere] wide:pt-16">
              {reading ? (
                `${reading.filename} is being read: ${progress(reading)}.`
              ) : (
                <>
                  Ask about the ticked filings. A number like{" "}
                  <span className="cite cursor-default">1</span> in the answer opens the page it
                  came from.
                </>
              )}
            </p>
          )}
          {asked.map(({ question, answer }, i) => (
            <article
              // biome-ignore lint/suspicious/noArrayIndexKey: turns are only added at the end
              key={i}
              ref={showFromTop}
              className="border-rule pt-6 pb-10 not-first:border-t last:min-h-full wide:pt-8"
            >
              <h2 className="mb-3 font-display text-2xl leading-tight font-medium text-pretty break-words">
                {question}
              </h2>
              <AnswerText question={question} answer={answer} {...citing} />
            </article>
          ))}
        </div>
      </div>
      <div id="spoken" aria-live="polite" className="sr-only">
        {last?.sentences.map(
          (sentence, i) =>
            // biome-ignore lint/suspicious/noArrayIndexKey: sentences are only added at the end
            sentence.closed && <p key={i}>{spoken(sentence)}</p>,
        )}
      </div>
      <div className="border-t border-rule px-4 pt-4 pb-4 wide:px-8 wide:pb-6">
        <div className="mx-auto max-w-[42rem]">
          {error && (
            <p role="alert" className="mb-2 text-pencil">
              {error}
            </p>
          )}
          <div className="question-box flex items-end gap-2 rounded-lg border border-line bg-white p-1.5">
            <textarea
              rows={1}
              aria-label="Your question"
              aria-describedby="searched"
              placeholder="Ask a question"
              maxLength={MAX_QUESTION}
              className="field-sizing-content max-h-40 min-w-0 grow resize-none px-2.5 py-2 placeholder:text-soft focus:outline-none"
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
              onKeyDown={onKeyDown}
            />
            {/* one button, so that the focus stays when it changes */}
            <button
              type="button"
              className="button"
              aria-disabled={!streaming && (!draft.trim() || searched.length === 0)}
              // the second click of a double click would stop the answer
              onClick={(event) => (streaming ? event.detail < 2 && stop() : submit())}
            >
              {streaming ? "Stop" : "Ask"}
            </button>
          </div>
          <p id="searched" className="mt-2 text-sm text-soft">
            {whatIsSearched(documents, searched.length)}
          </p>
        </div>
      </div>
    </>
  );
}

/** The new question goes to the top and stays there, so that the text doesn't move while read. */
const showFromTop = (article: HTMLElement | null) => article?.scrollIntoView();

function whatIsSearched(documents: Document[], searched: number): string {
  if (searched) return `Searches ${searched} ${searched === 1 ? "filing" : "filings"}.`;
  if (documents.some(({ status }) => status === "ready")) return "Tick a filing to search it.";
  return documents.every(({ status }) => status === "failed")
    ? "There is no filing to search. Upload a PDF first."
    : "You can ask as soon as a filing has been read.";
}

function AnswerText({ question, answer, ...citing }: Citing & Asked) {
  const { sentences, trace, state, error, requestId, ms } = answer;
  return (
    <>
      {sentences.length > 0 && (
        <p className="text-[1.0625rem] leading-[1.75] break-words whitespace-pre-wrap">
          {sentences.map((sentence, i) => (
            // biome-ignore lint/suspicious/noArrayIndexKey: sentences are only added at the end
            <SentenceText key={i} sentence={sentence} {...citing} />
          ))}
          {state !== "streaming" && !sentences.at(-1)?.closed && (
            <span className="note note-problem">not checked</span>
          )}
        </p>
      )}
      {state === "streaming" && sentences.length === 0 && (
        <p className="text-soft motion-safe:animate-pulse">
          {trace ? "Reading the passages found" : "Searching the filings"}
        </p>
      )}
      {state === "stopped" && <p className="mt-3 text-soft">Stopped.</p>}
      {state === "error" && (
        <p role="alert" className="mt-3 text-pencil">
          {requestId ? `${error} (Request ${requestId})` : error}
        </p>
      )}
      {sentences.length > 0 && (
        <p className="mt-4 text-sm text-pretty text-soft">
          Quotes are checked word for word. Whether they support the claim is not.
        </p>
      )}
      {trace && <Found question={question} trace={trace} ms={ms} />}
    </>
  );
}

function SentenceText({ sentence, opened, onOpen }: Citing & { sentence: Sentence }) {
  return (
    <>
      {sentence.parts.map((part, i) => {
        // biome-ignore-start lint/suspicious/noArrayIndexKey: parts are only added at the end
        if (part.type === "text") return <span key={i}>{part.text}</span>;
        if (part.type === "sum") {
          return (
            <span key={i} className="note text-blotter">
              {sumText(part.expression)}
            </span>
          );
        }
        return (
          <span key={i}>
            {part.document_id && (
              <button
                type="button"
                className={part.found ? "cite" : "cite cite-lost"}
                title={`${part.filename}, page ${part.page}`}
                aria-label={sourceName(part)}
                aria-current={part === opened || undefined}
                onClick={(event) => onOpen(part, event.currentTarget)}
              >
                {part.number}
              </button>
            )}
            {!part.found && <span className="note note-problem">quote not found</span>}
          </span>
        );
        // biome-ignore-end lint/suspicious/noArrayIndexKey: parts are only added at the end
      })}
      {problems(sentence).map((problem) => (
        <span key={problem} className="note note-problem">
          {problem}
        </span>
      ))}
    </>
  );
}

const sourceName = ({ number, filename, page }: Citation) =>
  `Source ${number}, ${filename}, page ${page}`;

const sumText = (expression: string) => `calculated: ${expression}`;

const problems = ({ noSource, numbers }: Sentence) => [
  ...[...new Set(numbers)].map((number) => `number not in the source: ${number}`),
  ...(noSource ? ["no source"] : []),
];

function spoken(sentence: Sentence): string {
  const text = (part: Part) => {
    if (part.type === "text") return part.text;
    if (part.type === "sum") return ` (${sumText(part.expression)})`;
    return part.found ? ` (source ${part.number})` : " (quote not found)";
  };
  return [sentence.parts.map(text).join(""), ...problems(sentence)].join(" ");
}

/** Without citations and marks, for the model to understand a follow-up question. */
const textOf = ({ sentences }: Answer) =>
  sentences
    .flatMap(({ parts }) => parts)
    .map((part) => (part.type === "text" ? part.text : ""))
    .join("")
    .trim();

function Found({ question, trace, ms }: { question: string; trace: Trace; ms: Answer["ms"] }) {
  const rewritten = trace.question !== question;
  const times = [
    rewritten && ["Rewriting the question", trace.ms.rewrite],
    ["Turning the question into a vector", trace.ms.embed],
    ["Searching", trace.ms.search],
    ms && ["First words, from the start", ms.first_token],
    ms && ["Whole answer, from the start", ms.total],
  ].filter((time) => !!time) as [string, number][];
  return (
    <details className="mt-3 text-sm">
      <summary className="w-fit cursor-pointer py-1 text-blotter underline-offset-4 hover:underline">
        How this was found{ms && ` (${duration(ms.total)})`}
      </summary>
      <div className="mt-2 flex flex-col gap-4">
        {rewritten && (
          <p>
            <span className="text-soft">Searched for: </span>
            <span className="break-words">{trace.question}</span>
          </p>
        )}
        <table className="w-full border-collapse text-left [&_td]:py-1 [&_td]:pr-4">
          <thead className="align-bottom text-soft">
            <tr>
              <th className="font-normal">Filing</th>
              <th className="w-12 font-normal">Page</th>
              <th className="w-20 font-normal">Rank by meaning</th>
              <th className="w-18 font-normal">Rank by words</th>
            </tr>
          </thead>
          <tbody>
            {trace.hits.map((hit, i) => (
              // biome-ignore lint/suspicious/noArrayIndexKey: the list never changes
              <tr key={i} className="align-baseline">
                <td title={hit.filename}>
                  <span className="line-clamp-2 [overflow-wrap:anywhere]">{hit.filename}</span>
                </td>
                <td>{hit.page}</td>
                <td>{hit.vector_rank ?? "none"}</td>
                <td>{hit.keyword_rank ?? "none"}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <dl className="grid w-fit grid-cols-[auto_auto] gap-x-6 gap-y-1">
          {times.map(([step, time]) => (
            <div key={step} className="contents">
              <dt className="text-soft">{step}</dt>
              <dd className="text-right">{duration(time)}</dd>
            </div>
          ))}
        </dl>
      </div>
    </details>
  );
}

const duration = (ms: number) => (ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`);
