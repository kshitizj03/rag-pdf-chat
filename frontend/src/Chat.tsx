import { type Dispatch, type Ref, type SetStateAction, useEffect, useRef, useState } from "react";
import {
  type Answer,
  applyEvent,
  type Citation,
  firstFound,
  NEW_ANSWER,
  type Part,
  type Sentence,
  type Trace,
} from "./answer";
import { ApiError, ask, type Document, type Turn } from "./api";
import { describe, progress } from "./Documents";
import { QuestionBox } from "./QuestionBox";
import { TryAgain } from "./Start";
import { canBeAsked, exampleReports, nameOf, type Sample } from "./samples";
import { SERVER_NEWS, type Server } from "./server";

const HISTORY_TURNS = 3;

export type Asked = {
  question: string;
  answer: Answer;
  /** Where a recorded answer comes from. It is never shown without saying so. */
  sample?: Sample;
};

type Citing = {
  /** The citation whose page is open. */
  opened: Citation | undefined;
  onOpen: (citation: Citation) => void;
};

type Props = Citing & {
  server: Server;
  /** Asks the server again after it was given up. */
  onTryAgain: () => void;
  /** What scrolls. It can take the focus, as anything around it would keep Page Down from it. */
  scroller: Ref<HTMLDivElement>;
  draft: string;
  onDraft: Dispatch<SetStateAction<string>>;
  /** The draft has been sent already, on the start screen. */
  askNow: boolean;
  /** null until the first list */
  documents: Document[] | null;
  unticked: ReadonlySet<string>;
  asked: Asked[];
  onAsked: Dispatch<SetStateAction<Asked[]>>;
  /** A document in the list doesn't exist any more. */
  onGone: () => void;
  /** A complete answer, unless the reader has opened or closed a source while it ran. */
  onAnswered: (firstFound: Citation) => void;
};

export function Chat(props: Props) {
  const { server, unticked, asked, onAsked, onGone, onAnswered, ...rest } = props;
  const { onTryAgain, scroller, draft, onDraft, askNow, documents: list, ...citing } = rest;
  const documents = list ?? [];
  const [error, setError] = useState("");
  const running = useRef<AbortController>(null);
  useEffect(() => () => running.current?.abort(), []);
  const sourceChanged = useRef(false);
  // biome-ignore lint/correctness/useExhaustiveDependencies: whenever one is opened or closed
  useEffect(() => {
    sourceChanged.current = true;
  }, [citing.opened]);

  const searched = documents.filter(({ id, status }) => status === "ready" && !unticked.has(id));
  // the list with its progress is out of sight
  const reading =
    searched.length === 0 &&
    documents.find(({ status }) => status === "queued" || status === "processing");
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
    onDraft("");
    const history = asked
      .filter(({ answer }) => answer.state === "done") // a part of one explains nothing
      .filter(
        ({ question, sample }, _, done) =>
          // asked live too, its live answer is enough
          !sample || !done.some((turn) => !turn.sample && turn.question === question),
      )
      .map(({ question, answer }) => ({ question, answer: textOf(answer) }))
      .filter(({ answer }) => answer)
      .slice(-HISTORY_TURNS);
    if (!(await send(question, history, searched))) onDraft((draft) => draft || question);
  }

  // In development strict mode runs this twice and the question is sent twice, the first one
  // cancelled at once by the effect above. The built site has no such second run.
  // biome-ignore lint/correctness/useExhaustiveDependencies: once, when the chat appears
  useEffect(() => {
    if (askNow) submit();
  }, []);

  /** False if the question was refused. */
  async function send(question: string, history: Turn[], searched: Document[]): Promise<boolean> {
    const controller = new AbortController();
    running.current = controller;
    const { signal } = controller;
    setError("");
    onAsked([...asked, { question, answer: NEW_ANSWER }]);
    sourceChanged.current = false;
    let answer = NEW_ANSWER;
    try {
      const events = ask({
        question,
        history,
        documentIds: searched.map(({ id }) => id),
        signal,
      });
      for await (const event of events) {
        if (signal.aborted) return true; // by now the last answer may be another one
        const changed = applyEvent(answer, event);
        answer = changed;
        changeAnswer(() => changed);
      }
      const first = firstFound(answer);
      if (first && answer.state === "done" && !answer.declined && !sourceChanged.current) {
        onAnswered(first);
      }
    } catch (error) {
      if (signal.aborted) return true;
      onAsked(asked);
      if (error instanceof ApiError && error.status === 404) {
        setError("A ticked document is no longer available. Ask again to search the others.");
        onGone();
      } else {
        setError(describe(error));
      }
      return false;
    }
    return true;
  }

  const reports = exampleReports(list);
  /** Why it can't be asked live, as the end of "Ask it live: ..." */
  const notLive = (sample: Sample) =>
    streaming
      ? "when this answer is finished."
      : server === "away"
        ? "not available right now."
        : server !== "ready"
          ? "as soon as the server has started."
          : !list
            ? "as soon as the example reports are loaded."
            : canBeAsked(sample, reports)
              ? ""
              : "a report it needs isn't available right now.";

  function stop() {
    running.current?.abort();
    changeAnswer((answer) => ({ ...answer, state: "stopped" }));
  }

  return (
    <>
      <div
        ref={scroller}
        tabIndex={-1}
        className="min-h-0 grow overflow-y-auto px-4 focus-visible:-outline-offset-2 wide:px-8.5"
      >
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
                  Ask about{" "}
                  {searched.length === 1 ? nameOf(searched[0].filename) : "the ticked documents"}. A
                  number like <span className="cite cursor-default">1</span> in the answer opens the
                  page it came from.
                </>
              )}
            </p>
          )}
          {asked.map(({ question, answer, sample }, i) => (
            <article
              // biome-ignore lint/suspicious/noArrayIndexKey: turns are only added at the end
              key={i}
              ref={showFromTop}
              className="border-line pt-6 pb-10 not-first:border-t last:min-h-full wide:pt-8"
            >
              <h2
                // the button that opened a recorded answer is gone
                ref={sample && takeFocus}
                aria-describedby={sample && `recorded-${i}`}
                tabIndex={sample && -1}
                className={`mb-4 font-serif leading-[1.1] text-pretty break-words ${
                  // a long one would push its answer out of sight
                  question.length > 150 ? "text-2xl" : "text-[1.875rem] wide:text-[2.3125rem]"
                }`}
              >
                {question}
              </h2>
              {sample && (
                <p className="mb-4 text-sm text-muted">
                  <span id={`recorded-${i}`}>Recorded answer.</span>{" "}
                  <button
                    type="button"
                    className="cursor-pointer underline underline-offset-2 hover:text-ink aria-disabled:cursor-default aria-disabled:no-underline"
                    aria-disabled={notLive(sample) !== ""}
                    aria-describedby={`not-live-${i}`}
                    // a double click on the sample may end here
                    onClick={(event) =>
                      event.detail < 2 && !notLive(sample) && send(question, [], reports)
                    }
                  >
                    Ask it live
                  </button>
                  {notLive(sample) && ": "}
                  <span id={`not-live-${i}`}>{notLive(sample)}</span>
                </p>
              )}
              <AnswerText question={question} answer={answer} sample={sample} {...citing} />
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
        {!error && last && (asked.at(-1)?.sample ? "Recorded answer." : statusOf(last))}
      </p>
      <div className="relative px-4 pt-3 pb-4 before:pointer-events-none before:absolute before:inset-x-4 before:bottom-full before:h-6 before:bg-linear-to-t before:from-paper wide:px-8.5">
        <div className="mx-auto max-w-[42rem]">
          {error && (
            <p role="alert" className="mb-2 text-problem">
              {error}
            </p>
          )}
          <QuestionBox
            label="Your question"
            placeholder="Ask a question"
            describedBy="searched"
            draft={draft}
            onDraft={onDraft}
            ready={searched.length > 0}
            onSubmit={submit}
            streaming={streaming}
            onStop={stop}
          />
          {/* its place stays, so that the box doesn't move */}
          <div className="mt-2 min-h-5 text-sm text-muted">
            <span id="searched">
              {SERVER_NEWS[server] ||
                (list ? whatIsMissing(list, searched.length) : "The documents aren't loaded yet.")}
            </span>{" "}
            {server === "away" && <TryAgain onClick={onTryAgain} />}
          </div>
        </div>
      </div>
    </>
  );
}

const takeFocus = (heading: HTMLElement | null) => heading?.focus();

/** The new question goes to the top and stays there, so that the text doesn't move while read. */
const showFromTop = (article: HTMLElement | null) => article?.scrollIntoView();

/** Only what keeps the visitor from asking. */
function whatIsMissing(documents: Document[], searched: number): string {
  if (searched) return "";
  if (documents.some(({ status }) => status === "queued" || status === "processing")) {
    return "You can ask as soon as your document has been read.";
  }
  return documents.some(({ status }) => status === "ready")
    ? "Tick a document to search it."
    : "There is no document to search. Upload a PDF first.";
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

function AnswerText({ question, answer, sample, ...citing }: Citing & Asked) {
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
        <p className="mt-5 text-sm text-pretty text-muted">
          Quotes are checked word for word. Whether they support the claim is not.
        </p>
      )}
      {trace && <Found question={question} trace={trace} ms={ms} sample={sample} />}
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
                title={`${nameOf(part.filename)}, page ${part.page}`}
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
  `Source ${number}, ${nameOf(filename)}, page ${page}`;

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

type Finding = { question: string; trace: Trace; ms: Answer["ms"]; sample?: Sample };

function Found({ question, trace, ms, sample }: Finding) {
  const rewritten = trace.question !== question;
  const times = [
    rewritten && ["Rewriting the question", trace.ms.rewrite],
    ["Turning the question into a vector", trace.ms.embed],
    ["Searching", trace.ms.search],
    ms && ["First words, from the start", ms.first_token],
    ms && ["Whole answer, from the start", ms.total],
  ].filter((time) => !!time) as [string, number][];
  return (
    <details className="mt-1 text-sm">
      <summary className="w-fit cursor-pointer py-1 text-muted underline-offset-4 hover:underline">
        How this was found{ms && ` (${duration(ms.total)})`}
      </summary>
      <div className="mt-2 flex flex-col gap-4">
        {sample && (
          <p>
            Recorded on {day(sample.recorded_on)} with {sample.model.split("/").at(-1)}.
          </p>
        )}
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
                  <span className="line-clamp-2 [overflow-wrap:anywhere]">
                    {nameOf(hit.filename)}
                  </span>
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

const day = (date: string) =>
  new Date(date).toLocaleDateString("en-GB", {
    day: "numeric",
    month: "long",
    year: "numeric",
    timeZone: "UTC",
  });

const duration = (ms: number) => (ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`);
