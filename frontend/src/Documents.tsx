import {
  type Dispatch,
  type SetStateAction,
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";
import { ApiError, type Document, deleteDocument, listDocuments, uploadDocument } from "./api";
import { nameOf } from "./samples";
import type { Server } from "./server";

const POLL_MS = 2000;
const MAX_MB = Number(import.meta.env.VITE_MAX_UPLOAD_MB);
const FATE =
  "Passages are sent to Cloudflare to be processed. Files can't be opened after 24 hours and are" +
  " deleted the next time the server runs, or at once when you delete them. Your browser may keep" +
  " page images for up to a day.";
const WAIT = "Wait until the last upload or deletion is finished.";

type Props = {
  /** The start screen, which has the upload but not the list. */
  start: boolean;
  server: Server;
  /** null until the first answer */
  documents: Document[] | null;
  onDocuments: Dispatch<SetStateAction<Document[] | null>>;
  /** Not the ticked ones, so that a document that becomes ready is ticked without a click. */
  unticked: ReadonlySet<string>;
  onUnticked: (unticked: ReadonlySet<string>) => void;
  /** Where messages go while this list is out of sight. */
  place: HTMLElement | null;
  /** How many have been asked. The next one clears the messages in `place`. */
  questions: number;
  /** A change asks for the list again. */
  gone: number;
  onDeleted: (id: string) => void;
};

export function Documents(props: Props) {
  const { start, server, documents, onDocuments, unticked, onUnticked } = props;
  const { place, questions, gone } = props;
  const [listError, setListError] = useState("");
  const [error, setError] = useState("");
  const [pending, setPending] = useState("");
  const [announcement, setAnnouncement] = useState("");
  const heading = useRef<HTMLHeadingElement>(null);
  const deleteButton = useRef<HTMLButtonElement>(null);
  const statuses = useRef(new Map<string, Document["status"]>());
  const input = useRef<HTMLInputElement>(null);
  const latest = useRef(0);

  const refresh = useCallback(async () => {
    // a list asked for before an upload or a deletion must not replace the one asked for after it
    const mine = ++latest.current;
    try {
      const list = await listDocuments();
      if (mine !== latest.current) return;
      onDocuments(list);
      setListError("");
      setListErrorMoved(false);
    } catch (error) {
      if (mine === latest.current) setListError(describe(error));
    }
  }, [onDocuments]);

  // biome-ignore lint/correctness/useExhaustiveDependencies: again when a document is gone
  useEffect(() => {
    if (server === "ready") refresh();
  }, [server, refresh, gone]);

  const reading = documents?.filter(({ status }) => status === "queued" || status === "processing");
  const busy = !!reading?.length;
  useEffect(() => {
    if (!busy) return;
    let timer = setTimeout(poll, POLL_MS);
    let stopped = false;
    async function poll() {
      if (!document.hidden) await refresh();
      if (!stopped) timer = setTimeout(poll, POLL_MS);
    }
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [busy, refresh]);

  useEffect(() => {
    const before = statuses.current;
    statuses.current = new Map(documents?.map(({ id, status }) => [id, status]));
    const news = documents
      ?.filter(({ id, status }) => before.has(id) && before.get(id) !== status)
      .filter(({ status }) => status === "ready" || status === "failed")
      .map((item) =>
        item.status === "ready"
          ? `${item.filename} is ready.`
          : `${item.filename} failed: ${progress(item)}`,
      );
    if (news?.length) setAnnouncement(news.join(" "));

    if (deleteButton.current && !deleteButton.current.isConnected) {
      deleteButton.current = null;
      // the focus was on the button that is gone, unless the visitor has moved it
      if (document.activeElement === document.body) heading.current?.focus();
    }
  }, [documents]);

  // An alert would be announced again in another place.
  const [shownIn, setShownIn] = useState(place);
  const [listErrorMoved, setListErrorMoved] = useState(false);
  if (place !== shownIn) {
    setShownIn(place);
    setListErrorMoved(listError !== "");
    if (place) setError("");
  }

  const hidden = place !== null;
  // biome-ignore lint/correctness/useExhaustiveDependencies: a question ends the old messages too
  useEffect(() => {
    if (!hidden) return; // when the list closes, they have been seen in it
    setError("");
    setAnnouncement("");
  }, [hidden, questions]);

  async function run(label: string, action: () => Promise<unknown>) {
    setPending(label);
    setAnnouncement(label);
    setError("");
    let problem = "";
    try {
      await action();
    } catch (error) {
      problem = describe(error);
    }
    setError(problem);
    setPending("");
    setAnnouncement((news) => (news === label ? "" : news));
    await refresh();
  }

  // while the page is only just checking, the server is most likely awake
  const refused =
    server === "starting"
      ? "You can upload a PDF as soon as the server has started."
      : server === "away"
        ? "Uploads aren't available right now."
        : pending && WAIT;

  async function upload(files: File[]) {
    if (files.length === 0) return;
    if (refused) return setError(refused);
    const [file] = files;
    if (files.length > 1) return setError("Drop one PDF at a time.");
    if (file.size > MAX_MB * 1024 * 1024) {
      return setError(`The file is larger than ${MAX_MB} MB.`);
    }
    // a folder can be dropped too, and can't be read
    const start = await file
      .slice(0, 4)
      .text()
      .catch(() => "");
    if (start !== "%PDF") return setError("This file is not a PDF.");
    await run(`Uploading ${file.name}`, async () => {
      const added = await uploadDocument(file);
      // shown without waiting for the next list, which may already hold it
      onDocuments((list) => [added, ...(list ?? []).filter(({ id }) => id !== added.id)]);
    });
  }

  // The whole page takes files: one dropped beside a smaller area would replace the page.
  useEffect(() => {
    const hasFiles = (event: DragEvent) => event.dataTransfer?.types.includes("Files");
    function over(event: DragEvent) {
      if (hasFiles(event)) event.preventDefault();
    }
    function drop(event: DragEvent) {
      if (!hasFiles(event)) return;
      event.preventDefault();
      upload([...(event.dataTransfer?.files ?? [])]);
    }
    window.addEventListener("dragover", over);
    window.addEventListener("drop", drop);
    return () => {
      window.removeEventListener("dragover", over);
      window.removeEventListener("drop", drop);
    };
  });

  function remove({ id, filename }: Document, button: HTMLButtonElement) {
    if (pending) return setError(WAIT);
    if (window.confirm(`Delete ${filename}?`)) {
      deleteButton.current = button;
      run(`Deleting ${filename}`, async () => {
        await deleteDocument(id).catch((error) => {
          if (error.status === 404) props.onDeleted(id); // deleted in another tab
          throw error;
        });
        props.onDeleted(id);
        onDocuments((list) => (list ?? []).filter((item) => item.id !== id));
        setAnnouncement(`Deleted ${filename}`);
      });
    }
  }

  function toggle(id: string) {
    const next = new Set(unticked);
    if (!next.delete(id)) next.add(id);
    onUnticked(next);
  }

  // a refusal that isn't true any more
  // biome-ignore lint/correctness/useExhaustiveDependencies: when the server has started
  useEffect(() => setError(""), [server]);

  const listProblem = listError && (
    <p role={listErrorMoved ? undefined : "alert"} className="text-sm text-problem">
      {listError}{" "}
      <button type="button" className="underline" onClick={refresh}>
        Try again
      </button>
    </p>
  );
  const problem = error && (
    <p role="alert" className="text-sm text-problem">
      {error}
    </p>
  );
  const news = new Set([
    pending || announcement,
    // before the first question, the chat itself shows the progress if there is nothing to search
    ...(questions > 0 ||
    documents?.some(({ id, status }) => status === "ready" && !unticked.has(id))
      ? (reading ?? []).map((item) => `${item.filename}: ${progress(item)}`)
      : []),
  ]);

  const groups: [string, Document[]][] = [
    ["Your documents, which only you can see", (documents ?? []).filter(({ shared }) => !shared)],
    ["Example reports, for everyone to try", (documents ?? []).filter(({ shared }) => shared)],
  ];
  const row = (item: Document) => (
    <li key={item.id} className="flex items-start gap-2">
      <label className="flex min-w-0 grow items-start gap-2.5">
        <input
          type="checkbox"
          className="mt-0.5 size-[1.0625rem] shrink-0 accent-ink aria-disabled:opacity-50"
          aria-label={nameOf(item.filename)}
          aria-describedby={`status-${item.id}`}
          // not disabled, which Tab would skip together with the progress
          aria-disabled={item.status !== "ready"}
          checked={item.status === "ready" && !unticked.has(item.id)}
          onChange={() => item.status === "ready" && toggle(item.id)}
        />
        <span className="min-w-0">
          <span
            title={item.filename}
            className="line-clamp-3 leading-snug [overflow-wrap:anywhere]"
          >
            {nameOf(item.filename)}
          </span>
          <span id={`status-${item.id}`} className="block text-sm text-muted">
            {progress(item)}
          </span>
        </span>
      </label>
      {!item.shared && (
        <button
          type="button"
          className="shrink-0 cursor-pointer text-sm text-muted underline underline-offset-2 hover:text-ink aria-disabled:cursor-default aria-disabled:no-underline"
          aria-label={`Delete ${item.filename}`}
          aria-disabled={pending !== ""}
          onClick={(event) => remove(item, event.currentTarget)}
        >
          Delete
        </button>
      )}
    </li>
  );

  return (
    <section aria-labelledby="documents" className="flex flex-col gap-5">
      <h2 id="documents" ref={heading} tabIndex={-1} className="font-medium">
        Documents to search
      </h2>

      {!start && documents === null && !listError && (
        <p>{server === "away" ? "Not available right now." : "Loading..."}</p>
      )}
      {!start &&
        groups.map(
          ([title, items]) =>
            items.length > 0 && (
              <div key={title} className="flex flex-col gap-3">
                <h3 className="text-sm text-muted">{title}</h3>
                <ul aria-label={title} className="flex flex-col gap-3">
                  {items.map(row)}
                </ul>
              </div>
            ),
        )}
      {!hidden && listProblem}
      {place &&
        createPortal(
          <div className="mx-auto my-2 flex w-[calc(100%-2rem)] max-w-[42rem] flex-col gap-1 rounded-md bg-panel px-3 py-2 text-sm text-ink [overflow-wrap:anywhere] empty:hidden [&_:focus-visible]:outline-ink">
            {[...news].map((text) => text && <p key={text}>{text}</p>)}
            {problem}
            {listProblem}
          </div>,
          place,
        )}

      <div className="upload">
        <input
          ref={input}
          type="file"
          accept=".pdf,application/pdf"
          hidden
          onChange={(event) => {
            upload([...(event.target.files ?? [])]);
            event.target.value = ""; // so that the same file can be chosen again
          }}
        />
        <button
          type="button"
          className={`self-start ${documents?.length === 0 ? "button" : "button-quiet"}`}
          aria-describedby="upload-notice"
          aria-disabled={refused !== ""}
          onClick={() => (refused ? setError(refused) : input.current?.click())}
        >
          Upload a PDF
        </button>
        <p className="text-sm break-words empty:hidden">{pending}</p>
        {/* a closed drawer would silence it */}
        {createPortal(
          <p role="status" className="sr-only">
            {announcement}
          </p>,
          document.body,
        )}
        {!hidden && problem}
        <div id="upload-notice" className="max-w-[36rem] text-sm text-muted">
          Up to {MAX_MB} MB, public documents only.
          <details>
            <summary className="w-fit cursor-pointer underline-offset-4 hover:underline">
              What happens to my file?
            </summary>
            {FATE}
          </details>
        </div>
      </div>
    </section>
  );
}

export function progress({ status, error, page_count, pages_done }: Document): string {
  switch (status) {
    case "queued":
      return "waiting to be read";
    case "processing":
      return page_count ? `page ${pages_done} of ${page_count}` : "reading";
    case "ready":
      return page_count === 1 ? "1 page" : `${page_count} pages`;
    case "failed":
      return error ?? "This document could not be read.";
  }
}

/** What the visitor reads about an error. */
export function describe(error: unknown): string {
  if (!(error instanceof ApiError)) return "Something went wrong. Try again in a moment.";
  // the ID helps to find a fault of ours in the log, and is only noise after a refusal
  return error.status >= 500 && error.requestId
    ? `${error.message} (Request ${error.requestId})`
    : error.message;
}
