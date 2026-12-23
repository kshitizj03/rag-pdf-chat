import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import type { Citation } from "./answer";
import { type Document, listDocuments } from "./api";
import { type Asked, Chat } from "./Chat";
import { Documents } from "./Documents";
import { type Opened, Source } from "./Source";

export function App() {
  const wide = useWide();
  const [documents, setDocuments] = useState<Document[] | null>(null);
  const [unticked, setUnticked] = useState<ReadonlySet<string>>(new Set());
  const [asked, setAsked] = useState<Asked[]>([]);
  const [opened, setOpened] = useState<Opened | null>(null);
  const chat = useRef<HTMLElement>(null);
  const documentsPanel = useRef<HTMLElement>(null);
  const documentsButton = useRef<HTMLButtonElement>(null);

  // Until there is a document, the list is the way in. Later it is at the side or in a drawer, also
  // when the last document is gone: the question and the answers have to stay.
  const [start, setStart] = useState(true);
  if (start && documents?.length) setStart(false);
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

  /** At the end of an answer. It leaves a source alone that is open already. */
  function openFirst(citation: Citation) {
    if (query.matches) setOpened((opened) => opened ?? { citation, unasked: true });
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
      <header className="flex items-center justify-between gap-4 px-4 py-3 [grid-area:title] wide:px-6 wide:pt-5">
        <h1 className="font-display text-xl font-medium">Ask your filings</h1>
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
        <main className="px-4 pt-6 pb-2 [grid-area:chat] wide:px-6 wide:pt-20">
          <h2 className="max-w-[18em] font-display text-3xl leading-[1.08] font-medium text-balance wide:text-[3.5rem]">
            Ask a filing, then check the answer on its page
          </h2>
          <p className="mt-5 max-w-[36rem] text-lg text-pretty text-soft">
            Upload an annual report, or any PDF with text, and ask about it. Every quote in the
            answer is looked up in the PDF, and opens the page with its words highlighted.
          </p>
        </main>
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
          documents={documents}
          onDocuments={setDocuments}
          unticked={unticked}
          onUnticked={setUnticked}
          place={place}
          questions={asked.length}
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
      {!start && (
        <main ref={chat} className="flex min-h-0 min-w-0 flex-col [grid-area:chat]">
          <div ref={setChatPlace} />
          <Chat
            documents={documents ?? []}
            unticked={unticked}
            asked={asked}
            onAsked={setAsked}
            opened={opened?.citation}
            onOpen={(citation) => setOpened({ citation })}
            onAnswered={openFirst}
            // if this fails, the next question gets the same answer
            onGone={() => listDocuments().then(setDocuments, () => {})}
          />
        </main>
      )}
      <Source opened={opened} wide={wide} onClose={close} onPlace={setDialogPlace} />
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
