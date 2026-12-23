import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, type Document, deleteDocument, listDocuments, uploadDocument } from "./api";

const POLL_MS = 2000;
const MAX_MB = Number(import.meta.env.VITE_MAX_UPLOAD_MB);

type Props = {
  /** null until the first answer */
  documents: Document[] | null;
  onDocuments: (documents: Document[]) => void;
  /** Not the ticked ones, so that a document that becomes ready is ticked without a click. */
  unticked: ReadonlySet<string>;
  onUnticked: (unticked: ReadonlySet<string>) => void;
};

export function Documents({ documents, onDocuments, unticked, onUnticked }: Props) {
  const [listError, setListError] = useState("");
  const [error, setError] = useState("");
  const [pending, setPending] = useState("");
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
    } catch (error) {
      if (mine === latest.current) setListError(describe(error));
    }
  }, [onDocuments]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  const busy = documents?.some(({ status }) => status === "queued" || status === "processing");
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

  async function run(label: string, action: () => Promise<unknown>) {
    setPending(label);
    setError("");
    try {
      await action();
    } catch (error) {
      setError(describe(error));
    }
    await refresh();
    setPending("");
  }

  async function upload(files: File[]) {
    if (pending || files.length === 0) return;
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
    await run(`Uploading ${file.name}`, () => uploadDocument(file));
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

  function remove({ id, filename }: Document) {
    if (window.confirm(`Delete ${filename}?`)) {
      run(`Deleting ${filename}`, () => deleteDocument(id));
    }
  }

  function toggle(id: string) {
    const next = new Set(unticked);
    if (!next.delete(id)) next.add(id);
    onUnticked(next);
  }

  return (
    <section aria-labelledby="filings" className="flex flex-col gap-4">
      <h2 id="filings" className="font-semibold">
        Filings
      </h2>

      {documents === null && !listError && <p>Loading...</p>}
      {documents?.length === 0 && <p>No documents yet.</p>}
      <ul className="flex flex-col gap-3">
        {documents?.map((item) => (
          <li key={item.id} className="flex items-start gap-2">
            <label className="flex min-w-0 grow items-start gap-2">
              <input
                type="checkbox"
                className="mt-1"
                aria-label={item.filename}
                aria-describedby={`status-${item.id}`}
                disabled={item.status !== "ready"}
                checked={item.status === "ready" && !unticked.has(item.id)}
                onChange={() => toggle(item.id)}
              />
              <span className="min-w-0">
                <span className="block break-words">{item.filename}</span>
                <span id={`status-${item.id}`} className="block text-sm text-slate-600">
                  {progress(item)}
                </span>
              </span>
            </label>
            {!item.shared && (
              <button
                type="button"
                className="text-sm underline disabled:opacity-50"
                aria-label={`Delete ${item.filename}`}
                disabled={pending !== ""}
                onClick={() => remove(item)}
              >
                Delete
              </button>
            )}
          </li>
        ))}
      </ul>
      {listError && (
        <p role="alert" className="text-sm text-red-700">
          {listError}{" "}
          <button type="button" className="underline" onClick={refresh}>
            Try again
          </button>
        </p>
      )}

      <div className="flex flex-col gap-2">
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
          className="rounded border border-slate-400 px-3 py-2 hover:bg-slate-100 disabled:opacity-50"
          aria-describedby="upload-notice"
          disabled={pending !== ""}
          onClick={() => input.current?.click()}
        >
          Upload a PDF
        </button>
        <p role="status" className="text-sm break-words">
          {pending}
        </p>
        {error && (
          <p role="alert" className="text-sm text-red-700">
            {error}
          </p>
        )}
        <p id="upload-notice" className="text-sm text-slate-600">
          Or drop one anywhere on this page, up to {MAX_MB} MB. Use public documents only: passages
          are sent to Cloudflare to be processed. Files are deleted after 24 hours, or at once when
          you delete them.
        </p>
      </div>
    </section>
  );
}

function progress({ status, error, page_count, pages_done }: Document): string {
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

function describe(error: unknown): string {
  if (!(error instanceof ApiError)) return "Something went wrong. Try again in a moment.";
  // the ID helps to find a fault of ours in the log, and is only noise after a refusal
  return error.status >= 500 && error.requestId
    ? `${error.message} (Request ${error.requestId})`
    : error.message;
}
