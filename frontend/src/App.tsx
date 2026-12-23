import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { type Citation, firstFound } from "./answer";
import type { Document } from "./api";
import { type Asked, Chat } from "./Chat";
import { Documents } from "./Documents";
import { type Opened, Source } from "./Source";
import { ExamplePage, Start, TryAgain } from "./Start";
import { playSample, type Sample } from "./samples";
import { SERVER_NEWS, useServer } from "./server";

export function App() {
  const wide = useWide();
  const [server, askServer] = useServer();
  const [documents, setDocuments] = useState<Document[] | null>(null);
  const [unticked, setUnticked] = useState<ReadonlySet<string>>(new Set());
  const [draft, setDraft] = useState("");
  const [asked, setAsked] = useState<Asked[]>([]);
  const [opened, setOpened] = useState<Opened | null>(null);
  const [gone, setGone] = useState(0); // how often a question has found a document gone
  const chat = useRef<HTMLElement>(null);
  const content = useRef<HTMLDivElement>(null); // takes the focus when a control with it goes away
  const documentsPanel = useRef<HTMLElement>(null);
  const documentsButton = useRef<HTMLButtonElement>(null);

  // Until the first question or upload, which the example reports aren't. It doesn't come back when
  // the last document is gone: the question and the answers have to stay.
  const [start, setStart] = useState(true);
  const [askNow, setAskNow] = useState(false);
  const [left, setLeft] = useState<Element | null>(null); // what had the focus on the start screen
  function leave() {
    setStart(false);
    setLeft(document.activeElement);
  }
  if (start && (asked.length || documents?.some(({ shared }) => !shared))) leave();
  useEffect(() => {
    if (!left || left.isConnected || document.activeElement !== document.body) return;
    const same =
      left.closest(".question-box") &&
      chat.current?.querySelector<HTMLElement>(`.question-box ${left.tagName}`);
    (same || content.current)?.focus();
    if (left instanceof HTMLTextAreaElement && same instanceof HTMLTextAreaElement) {
      same.setSelectionRange(left.selectionStart, left.selectionEnd);
    }
  }, [left]);
  useEffect(() => {
    // the first upload has just closed the drawer around its button
    if (!start && !wide && documentsPanel.current?.contains(document.activeElement)) {
      documentsButton.current?.focus();
    }
  }, [start, wide]);

  // Where messages about documents go while the list is out of sight.
  const [drawer, setDrawer] = useState(false);
  const [chatPlace, setChatPlace] = useState<HTMLElement | null>(null);
  const [dialogPlace, setDialogPlace] = useState<HTMLElement | null>(null);
  const place = start || wide || drawer ? null : (dialogPlace ?? chatPlace);

  const open = (citation: Citation) => setOpened({ citation });

  /** At the end of an answer. What the reader has opened stays. */
  function openFirst(citation: Citation) {
    setOpened((opened) => (opened && !opened.unasked ? opened : { citation, unasked: true }));
  }
  function play(sample: Sample) {
    const answer = playSample(sample);
    setAsked((asked) => [...asked, { question: sample.question, answer, sample }]);
    // always its own page: another one beside it would look like its source
    const first = firstFound(answer);
    setOpened(first ? { citation: first, unasked: true } : null);
  }
  // as a dialog it would take the focus, for something the reader hasn't asked for
  if (!wide && opened?.unasked) setOpened(null);

  function tryAgain() {
    content.current?.focus({ preventScroll: true }); // the button goes away
    askServer();
  }

  function close() {
    setOpened(null);
    if (!chat.current?.contains(document.activeElement)) {
      chat.current?.querySelector<HTMLElement>("[aria-current]")?.focus(); // the open citation
    }
  }

  return (
    // biome-ignore lint/a11y/noStaticElementInteractions: a shortcut, the panel has a button too
    <div
      className={start ? "screen screen-start" : "screen"}
      onKeyDown={(event) => {
        // a dialog closes itself
        if (event.key === "Escape" && opened && wide && !event.nativeEvent.isComposing) close();
      }}
    >
      {/* one column on the start screen. Always there, so that an upload outlives that screen */}
      <div className={start ? "start-column" : "contents"}>
        <header
          className={`flex items-center justify-between gap-4 px-4 py-3 [grid-area:title] wide:pt-7 ${start ? "wide:px-11" : "wide:px-6"}`}
        >
          <h1 className="font-serif text-[1.5625rem] leading-none">Ask and Cite</h1>
          {!start && (
            <button
              type="button"
              ref={documentsButton}
              popoverTarget="documents-panel"
              className="button-quiet wide:hidden"
            >
              Documents
            </button>
          )}
        </header>
        {start && (
          <Start
            ref={content}
            documents={documents}
            draft={draft}
            onDraft={setDraft}
            onAsk={() => {
              setAskNow(true);
              leave();
            }}
            onPick={play}
          />
        )}
        <aside
          ref={documentsPanel}
          id="documents-panel"
          aria-label="Documents"
          // a closed drawer stays mounted, because it asks for the progress and takes dropped files
          popover={start || wide ? undefined : "auto"}
          className="documents"
          onToggle={(event) => setDrawer(event.newState === "open")}
          onBlur={({ currentTarget, relatedTarget }) => {
            // Tab would go on behind the drawer. A click on its button closes it anyway.
            if (
              drawer &&
              relatedTarget &&
              relatedTarget !== documentsButton.current &&
              !currentTarget.contains(relatedTarget)
            ) {
              currentTarget.hidePopover();
            }
          }}
        >
          <Documents
            start={start}
            server={server}
            documents={documents}
            onDocuments={setDocuments}
            unticked={unticked}
            onUnticked={setUnticked}
            place={place}
            questions={asked.length}
            gone={gone}
            onDeleted={(id) =>
              setOpened((opened) => (opened?.citation.document_id === id ? null : opened))
            }
          />
          {!start && (
            <button
              type="button"
              popoverTarget="documents-panel"
              popoverTargetAction="hide"
              className="button-quiet mt-6 wide:hidden"
            >
              Back to the questions
            </button>
          )}
        </aside>
        {start && SERVER_NEWS[server] && (
          <div className="sticky bottom-0 mt-auto border-t border-line bg-paper px-4 py-2.5 text-sm text-pretty wide:pr-2 wide:pl-11">
            {SERVER_NEWS[server]} {server === "away" && <TryAgain onClick={tryAgain} />}
          </div>
        )}
      </div>
      <p id="server-news" aria-live="polite" className="sr-only">
        {SERVER_NEWS[server]}
      </p>
      {!start && (
        <main ref={chat} className="flex min-h-0 min-w-0 flex-col [grid-area:chat]">
          <div ref={setChatPlace} />
          <Chat
            server={server}
            onTryAgain={tryAgain}
            scroller={content}
            draft={draft}
            onDraft={setDraft}
            askNow={askNow}
            documents={documents}
            unticked={unticked}
            asked={asked}
            onAsked={setAsked}
            opened={opened?.citation}
            onOpen={open}
            onAnswered={openFirst}
            onGone={() => setGone((gone) => gone + 1)}
            onSample={play}
          />
        </main>
      )}
      {start ? (
        <ExamplePage />
      ) : (
        <Source
          opened={opened}
          wide={wide}
          onOpen={open}
          onClose={close}
          onPlace={setDialogPlace}
        />
      )}
    </div>
  );
}

const query = window.matchMedia("(min-width: 1100px)"); // the breakpoint "wide" in index.css

function useWide(): boolean {
  return useSyncExternalStore(
    (changed) => {
      query.addEventListener("change", changed);
      return () => query.removeEventListener("change", changed);
    },
    () => query.matches,
  );
}
