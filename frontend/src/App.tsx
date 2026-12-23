import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { type Citation, firstFound } from "./answer";
import type { Document } from "./api";
import { type Asked, Chat } from "./Chat";
import { Documents } from "./Documents";
import { type Opened, Source } from "./Source";
import { Start, TryAgain } from "./Start";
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
  const [chats, setChats] = useState(0); // a new one drops what the old one still waits for
  const [left, setLeft] = useState<Element | null>(null); // what had the focus on the start screen
  function leave() {
    setStart(false);
    setLeft(document.activeElement);
  }
  const own = !!documents?.some(({ shared }) => !shared);
  // Whoever has a document of their own asks about that one. The example reports can be ticked again.
  const usable = !!documents?.some(({ shared, status }) => !shared && status !== "failed");
  const untickedAtFirst = () =>
    new Set(usable ? documents?.filter(({ shared }) => shared).map(({ id }) => id) : []);
  const [hadUsable, setHadUsable] = useState(false);
  if (documents && usable !== hadUsable) {
    setHadUsable(usable);
    setUnticked(untickedAtFirst());
  }
  if (start && (asked.length || own)) leave();
  function startOver() {
    setChats((chats) => chats + 1);
    setAsked([]);
    setOpened(null);
    setUnticked(untickedAtFirst());
    setAskNow(false);
    setStart(!own);
    setLeft(document.activeElement);
  }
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
    if (!start && documentsPanel.current?.contains(document.activeElement)) {
      documentsButton.current?.focus();
    }
  }, [start]);

  // Where messages about documents go while the list is out of sight.
  const [drawer, setDrawer] = useState(false);
  const [chatPlace, setChatPlace] = useState<HTMLElement | null>(null);
  const [dialogPlace, setDialogPlace] = useState<HTMLElement | null>(null);
  const place = start || drawer ? null : (dialogPlace ?? chatPlace);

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
          className={`flex flex-wrap items-center gap-2 px-4 py-3 [grid-area:title] wide:pt-6 ${start ? "" : "wide:px-8.5"}`}
        >
          <h1 className="mr-auto font-serif text-[1.5625rem] leading-none whitespace-nowrap">
            Ask and Cite
          </h1>
          {!start && (
            <>
              <button type="button" className="button-quiet" onClick={startOver}>
                New chat
              </button>
              <button
                type="button"
                ref={documentsButton}
                popoverTarget="documents-panel"
                className="button-quiet"
              >
                Documents
              </button>
            </>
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
          popover={start ? undefined : "auto"}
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
              className="button-quiet absolute top-3 right-4"
            >
              Close
            </button>
          )}
        </aside>
        {start && SERVER_NEWS[server] && (
          <div className="sticky bottom-0 mt-auto border-t border-line bg-paper px-4 py-2.5 text-sm text-pretty">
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
            key={chats}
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
          />
        </main>
      )}
      {!start && (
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
