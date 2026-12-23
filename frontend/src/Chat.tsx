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
  onOpen: (citation: Citation) => void;
};

type Props = Citing & {
  documents: Document[];
  unticked: ReadonlySet<string>;
  asked: Asked[];
  onAsked: Dispatch<SetStateAction<Asked[]>>;
  /** A document in the list doesn't exist any more. */
  onGone: () => void;
  /** A complete answer, unless the reader has opened or closed a source while it ran. */
  onAnswered: (firstFound: Citation) => void;
};

export function Chat(props: Props) {
  const { documents, unticked, asked, onAsked, onGone, onAnswered, ...citing } = props;
  const [draft, setDraft] = useState("");
  const [error, setError] = useState("");
  const running = useRef<AbortController>(null);
  useEffect(() => () => running.current?.abort(), []);
  const sourceChanged = useRef(false);
  // biome-ignore lint/correctness/useExhaustiveDependencies: whenever one is opened or closed
  useEffect(() => {
    sourceChanged.current = true;
  }, [citing.opened]);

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
    sourceChanged.current = false;
    let answer = NEW_ANSWER;
    try {
      const events = ask({
        question,
        history: asked
          .filter(({ answer }) => answer.state === "done") // a part of one explains nothing
          .map(({ question, answer }) => ({ question, answer: textOf(answer) }))
          .filter(({ answer }) => answer)
          .slice(-HISTORY_TURNS),
        documentIds: searched.map(({ id }) => id),
        signal,
      });
      for await (const event of events) {
        if (signal.aborted) return; // by now the last answer may be another one
        const changed = applyEvent(answer, event);
        answer = changed;
        changeAnswer(() => changed);
      }
      const first = answer.sentences.flatMap(({ parts }) => parts).find(isFound);
      if (first && answer.state === "done" && !answer.declined && !sourceChanged.current) {
        onAnswered(first);
      }
    } catch (error) {
      if (signal.aborted) return;
      onAsked(asked);
      setDraft((draft) => draft || question);
      if (error instanceof ApiError && error.status === 404) {
        setError("A ticked document is no longer available. Ask again to search the others.");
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
      <div className="min-h-0 grow overflow-y-auto px-4 wide:px-8.5">
        <div className="mx-auto h-full max-w-[42rem]">
          {asked.length === 0 && documents.length > 0 && (
            <p className="max-w-[32rem] pt-6 text-lg text-pretty text-muted [overflow-wrap:anywhere] wide:pt-16">
              {reading ? (
                reading.status === "queued" ? (
                  `${reading.filename} is waiting to be read.`
                ) : (
                  `${reading.filename} is being read${reading.page_count ? `: ${progress(reading)}` : ""}.`
                )
              ) : (
                <>
                  Ask about the ticked documents. A number like{" "}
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
              className="border-line pt-6 pb-10 not-first:border-t last:min-h-full wide:pt-8"
            >
              <h2
                className={`mb-5 font-serif leading-[1.1] text-pretty break-words ${
                  // a long one would push its answer out of sight
                  question.length > 150 ? "text-2xl" : "text-[1.875rem] wide:text-[2.3125rem]"
                }`}
              >
                {question}
              </h2>
              <AnswerText question={question} answer={answer} {...citing} />
            </article>
          ))}
        </div>
      </div>
      {/* after a refusal, the last answer is one that has been announced already */}
      <div id="spoken" aria-live="polite" className="sr-only">
        {!error &&
          last?.sentences.map(
            (sentence, i) =>
              // biome-ignore lint/suspicious/noArrayIndexKey: sentences are only added at the end
              sentence.closed && <p key={i}>{spoken(sentence)}</p>,
          )}
      </div>
      <p id="answer-status" aria-live="polite" className="sr-only">
        {!error && last && statusOf(last)}
      </p>
      <div className="relative px-4 pt-3 pb-4 before:pointer-events-none before:absolute before:inset-x-4 before:bottom-full before:h-6 before:bg-linear-to-t before:from-paper wide:px-8.5 wide:pb-6">
        <div className="mx-auto max-w-[42rem]">
          {error && (
            <p role="alert" className="mb-2 text-problem">
              {error}
            </p>
          )}
          <div className="question-box flex items-end gap-2 rounded-[11px] border-[1.5px] border-muted p-2">
            <textarea
              rows={1}
              aria-label="Your question"
              aria-describedby="searched"
              placeholder="Ask a question"
              maxLength={MAX_QUESTION}
              className="field-sizing-content max-h-40 min-w-0 grow resize-none px-2 py-2 placeholder:text-muted focus:outline-none"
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
          <p id="searched" className="mt-2 text-sm text-muted">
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
  if (searched) return `Searches ${searched} ${searched === 1 ? "document" : "documents"}.`;
  if (documents.some(({ status }) => status === "ready")) return "Tick a document to search it.";
  return documents.every(({ status }) => status === "failed")
    ? "There is no document to search. Upload a PDF first."
    : "You can ask as soon as a document has been read.";
}

/** What is announced beside the sentences. An error is an alert of its own. */
function statusOf(answer: Answer): string {
  if (answer.state === "streaming") {
    return answer.sentences.length ? "" : "Searching the documents.";
  }
  return [
    answer.state === "stopped" && "Stopped.",
    endsUnchecked(answer) && "The last sentence is not checked.",
  ]
    .filter(Boolean)
    .join(" ");
}

/** The server looks at a sentence when it is complete. */
const endsUnchecked = ({ state, sentences }: Answer) =>
  state !== "streaming" && sentences.at(-1)?.closed === false;

const isFound = (part: Part): part is Extract<Part, { type: "citation" }> =>
  part.type === "citation" && part.found && part.document_id !== null;

function AnswerText({ question, answer, ...citing }: Citing & Asked) {
  const { sentences, trace, state, error, requestId, ms } = answer;
  return (
    <>
      {sentences.length > 0 && (
        <p className="text-lg leading-[1.75] break-words whitespace-pre-wrap">
          {sentences.map((sentence, i) => (
            // biome-ignore lint/suspicious/noArrayIndexKey: sentences are only added at the end
            <SentenceText key={i} sentence={sentence} {...citing} />
          ))}
          {endsUnchecked(answer) && <span className="note note-problem">not checked</span>}
        </p>
      )}
      {state === "streaming" && sentences.length === 0 && (
        <p className="text-muted motion-safe:animate-pulse">
          {trace ? "Reading the passages found" : "Searching the documents"}
        </p>
      )}
      {state === "stopped" && <p className="mt-3 text-muted">Stopped.</p>}
      {state === "error" && (
        <p role="alert" className="mt-3 text-problem">
          {requestId ? `${error} (Request ${requestId})` : error}
        </p>
      )}
      {sentences.length > 0 && (
        <p className="mt-5 text-[0.90625rem] text-pretty text-muted">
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
            <span key={i} className="note">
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
                onClick={() => onOpen(part)}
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
  ...(numbers.length ? [`${[...new Set(numbers)].join(" and ")}: not in a quote`] : []),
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

const UNRANKED = "not in top 30"; // each search returns that many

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
      <summary className="w-fit cursor-pointer py-1 text-[0.9375rem] font-medium underline-offset-4 hover:underline">
        How this was found{ms && ` (${duration(ms.total)})`}
      </summary>
      <div className="mt-2 flex flex-col gap-4">
        {rewritten && (
          <p>
            <span className="text-muted">Searched for: </span>
            <span className="break-words">{trace.question}</span>
          </p>
        )}
        <table className="w-full border-collapse text-left [&_td]:py-1 [&_td]:pr-4">
          <thead className="align-bottom text-muted">
            <tr>
              <th className="font-normal">Document</th>
              <th className="w-12 font-normal">Page</th>
              <th className="w-18 font-normal">Rank by meaning</th>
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
                <td>{hit.vector_rank ?? UNRANKED}</td>
                <td>{hit.keyword_rank ?? UNRANKED}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <dl className="grid w-fit grid-cols-[auto_auto] gap-x-6 gap-y-1">
          {times.map(([step, time]) => (
            <div key={step} className="contents">
              <dt className="text-muted">{step}</dt>
              <dd className="text-right">{duration(time)}</dd>
            </div>
          ))}
        </dl>
      </div>
    </details>
  );
}

const duration = (ms: number) => (ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`);
