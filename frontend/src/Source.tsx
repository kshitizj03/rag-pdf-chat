import { type Ref, useEffect, useRef, useState } from "react";
import type { Citation } from "./answer";
import { ApiError, type Box, boxes, pageImage } from "./api";
import { describe } from "./Documents";

/** An object, because a click on the same citation opens it anew. */
export type Opened = {
  citation: Citation;
  /** Opened at the end of an answer and not by the reader, so nothing is announced. */
  unasked?: boolean;
};

type Page = {
  image?: string;
  /** Changes with every recorded page, whose address can be the last one's. */
  time?: number;
  /** The image has a size, so that highlights can be placed on it. */
  loaded?: boolean;
  /** Unknown until the server has answered, and empty if it can't tell where the words are. */
  highlights?: Box[];
  highlightsFailed?: boolean;
  error?: { text: string; final: boolean };
};

type Props = {
  opened: Opened | null;
  wide: boolean;
  onOpen: (citation: Citation) => void;
  onClose: () => void;
  /** The place in the dialog for messages about documents: everything behind it is inert. */
  onPlace: (place: HTMLElement | null) => void;
};

/** The page of a citation: beside the chat on a wide screen, otherwise a dialog over it. */
export function Source({ opened, wide, onOpen, onClose, onPlace }: Props) {
  const [page, setPage] = useState<Page>({});
  const closeButton = useRef<HTMLButtonElement>(null);
  // fitted at first, also on a phone: a table's row is highlighted at both ends
  const [large, setLarge] = useState(false);
  const times = useRef(0);

  useEffect(() => {
    const { document_id, page, passage, pieces, found, recorded } = opened?.citation ?? {};
    if (recorded) {
      setPage({ image: recorded.image, highlights: recorded.boxes, time: ++times.current });
      return;
    }
    setPage({});
    if (!document_id || !page || !pieces) return;
    const loading = new AbortController();
    const { signal } = loading;
    let url = "";
    const change = (news: Page) => signal.aborted || setPage((page) => ({ ...page, ...news }));
    const fail = (error: unknown, news: Page) => {
      if (error instanceof ApiError && error.status === 404) {
        change({ error: { final: true, text: "This page is no longer available." } });
        loading.abort();
      } else {
        change(news);
      }
    };

    // The browser keeps an image for a day. Without a request for the boxes, only the server's
    // answer to this one tells that the document is gone.
    pageImage(document_id, page, { signal, cache: found ? "default" : "no-cache" }).then(
      (image) => {
        if (signal.aborted) return URL.revokeObjectURL(image);
        url = image;
        change({ image });
      },
      (error) => {
        // a daily limit: trying again today can't work
        const final = error instanceof ApiError && error.status === 429;
        fail(error, { error: { final, text: describe(error) } });
      },
    );
    if (found && passage != null) {
      boxes(document_id, page, passage, pieces, signal).then(
        (highlights) => change({ highlights }),
        (error) => fail(error, { highlightsFailed: true }),
      );
    }
    return () => {
      loading.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [opened]);

  if (!opened) return wide && <Blank />;
  const { citation } = opened;
  const { image, loaded, highlights, highlightsFailed, error } = page;
  const quote = citation.pieces.join(" ... ");

  const content = (
    <>
      {!wide && <div ref={onPlace} />}
      <header className="flex items-start gap-3 px-4 pt-4 wide:px-6 wide:pt-5">
        <div className="min-w-0 grow wide:flex wide:items-baseline wide:gap-3 wide:pt-1">
          <h2 className="shrink-0 font-medium">Page {citation.page}</h2>
          <p
            title={citation.filename ?? undefined}
            className="line-clamp-2 text-[0.9375rem] text-desk-muted [overflow-wrap:anywhere]"
          >
            {citation.filename}
          </p>
        </div>
        {!error && (
          <button type="button" className="button-quiet" onClick={() => setLarge(!large)}>
            {large ? "Fit to width" : "Enlarge"}
          </button>
        )}
        <button
          type="button"
          ref={closeButton}
          className="button-quiet"
          // a dialog has to close first, or the citation behind it can't get the focus
          onClick={({ currentTarget }) => {
            const dialog = currentTarget.closest("dialog");
            if (dialog) dialog.close();
            else onClose();
          }}
        >
          Close
        </button>
      </header>
      <div className="px-4 pt-3 pb-4 wide:px-6">
        <p className="max-h-34 overflow-y-auto pb-1 font-serif text-[1.375rem] leading-[1.2] wide:text-[1.6875rem] [overflow-wrap:anywhere]">
          <q>{quote}</q>
        </p>
        <div aria-live={opened.unasked ? "off" : "polite"} className="text-sm">
          {error && <p className="mt-2">{error.text}</p>}
          {!error && !citation.found && (
            <p className="mt-2">The passage on this page doesn't contain these words.</p>
          )}
          {!error && highlights?.length === 0 && (
            <p className="mt-2">The exact place of these words on this page couldn't be found.</p>
          )}
          {!error && highlightsFailed && <p className="mt-2">The highlights couldn't be loaded.</p>}
          {!error && loaded && highlights && highlights.length > 0 && (
            // beside the chat the focus stays on the citation, so nothing has read the quote yet
            <p className="sr-only">
              {wide
                ? `Highlighted on the page: ${quote}`
                : "These words are highlighted on the page."}
            </p>
          )}
        </div>
        {(error ? !error.final : highlightsFailed) && (
          <button
            type="button"
            className="button-quiet mt-3"
            onClick={() => {
              closeButton.current?.focus(); // this one disappears, and Escape needs the focus here
              onOpen(citation);
            }}
          >
            Try again
          </button>
        )}
      </div>
      {!error && (
        // biome-ignore lint/a11y/noNoninteractiveTabindex: scrolls with the arrow keys
        <section tabIndex={0} aria-label="Page image" className="min-h-0 grow overflow-auto">
          <div
            className={`relative isolate mx-auto w-fit px-4 pb-4 wide:px-6 wide:pb-6 ${large ? "min-w-[180%]" : "min-w-full"}`}
          >
            <div className="relative bg-white shadow-page">
              {!loaded && <p className="aspect-[17/22] p-6 text-black/70">Loading the page</p>}
              {image && (
                <img
                  key={page.time}
                  src={image}
                  alt={`Page ${citation.page} of ${citation.filename}`}
                  className={loaded ? "block w-full" : "absolute size-px opacity-0"}
                  onLoad={() => setPage((page) => ({ ...page, loaded: true }))}
                  onError={() =>
                    setPage({
                      error: { final: false, text: "This page can't be shown right now." },
                    })
                  }
                />
              )}
              {/* a new size scrolls to the words again */}
              {loaded && highlights && (
                <Marks key={`${large}`} boxes={highlights} first={scrollTo} />
              )}
            </div>
          </div>
        </section>
      )}
    </>
  );

  return wide ? (
    <aside aria-label="Source" className="source">
      {content}
    </aside>
  ) : (
    <dialog aria-label="Source" className="source" ref={showModal} onClose={onClose}>
      {content}
    </dialog>
  );
}

/** The highlights, on a page that has its size. */
export function Marks({ boxes, first }: { boxes: Box[]; first?: Ref<HTMLElement> }) {
  return boxes.map(([x0, y0, x1, y1], i) => (
    <mark
      // biome-ignore lint/suspicious/noArrayIndexKey: the list never changes
      key={i}
      ref={i === 0 ? first : undefined}
      style={{
        left: percent(x0),
        top: percent(y0),
        width: percent(x1 - x0),
        height: percent(y1 - y0),
        animationDelay: `${i * 120}ms`,
      }}
    />
  ));
}

const percent = (fraction: number) => `${+(fraction * 100).toFixed(3)}%`;

// Outside of the component, so that React calls them once per element and not at every change.
const scrollTo = (mark: HTMLElement | null) =>
  mark?.scrollIntoView({ block: "center", inline: "start" });
const showModal = (dialog: HTMLDialogElement | null) => dialog?.showModal();

/** What the panel is for, until a citation is opened. */
function Blank() {
  const rows = [48, 60, 72, 84, 108, 120, 132, 144, 156, 180, 192, 204];
  return (
    <aside aria-label="Source" className="source items-center justify-center gap-6 p-8">
      <svg viewBox="0 0 170 220" aria-hidden="true" className="w-3/5 max-w-80 shadow-page">
        <path fill="#fff" d="M0 0h170v220H0z" />
        <path className="fill-(--on-marker)" d="M18 20h58v5H18z" />
        <path className="fill-marker" d="M14 129h142v10H14z" />
        {rows.map((y, i) => (
          <g key={y} className={y === 132 ? "fill-(--on-marker)" : "fill-[#c9cdc6]"}>
            <path
              d={`M18 ${y}h${[62, 48, 70, 54, 40, 66][i % 6]}v4h-${[62, 48, 70, 54, 40, 66][i % 6]}z`}
            />
            <path d={`M104 ${y}h18v4h-18zM134 ${y}h18v4h-18z`} />
          </g>
        ))}
      </svg>
      <p className="max-w-72 text-center text-desk-muted text-pretty">
        Open a source in an answer to see its words highlighted on the page.
      </p>
    </aside>
  );
}
