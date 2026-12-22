"""PDFs come from strangers, so they are only ever opened in a child process that can be killed."""

import multiprocessing
from pathlib import Path

# importing pymupdf takes about 5 s on the live host, so a new child gets its own, longer limit
STARTUP_SECONDS = 60


class BadPdf(Exception):
    """This file can never be read. `reason` is shown to the visitor."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class PdfTimeout(Exception):
    """The child hung or died. Worth retrying."""


def _clean(text: str) -> str:
    """Drop what Postgres can't store: NUL and lone surrogates."""
    return text.replace("\0", "").encode("utf-8", "ignore").decode()


def _serve(conn) -> None:
    import pymupdf  # only the child pays for it

    try:
        conn.send("ready")
        while True:
            path, start, stop = conn.recv()
            try:
                with pymupdf.open(path, filetype="pdf") as doc:
                    if doc.needs_pass:
                        reply = False, "This PDF is password-protected."
                    elif start is None:
                        reply = True, doc.page_count
                    else:
                        pages = range(start, stop)
                        reply = True, [_clean(doc[i].get_text("text", sort=True)) for i in pages]
            except Exception:
                reply = False, "This PDF could not be read."
            conn.send(reply)
    except (EOFError, OSError):  # the pipe closed: the parent is gone
        pass


class PdfReader:
    """One reused child. Not thread safe: make one call at a time."""

    def __init__(self, timeout_seconds: float):
        self.timeout_seconds = timeout_seconds
        self._process = None
        self._conn = None

    def page_count(self, path: Path) -> int:
        return self._call(path, None, None)

    def read_pages(self, path: Path, start: int, stop: int) -> list[str]:
        return self._call(path, start, stop)

    def close(self) -> None:
        if self._process is None:
            return
        self._conn.close()
        self._process.kill()
        self._process.join()
        self._process = None

    def _start(self) -> None:
        context = multiprocessing.get_context("spawn")
        self._conn, child_end = context.Pipe()
        process = context.Process(target=_serve, args=(child_end,), daemon=True)
        process.start()
        self._process = process
        child_end.close()
        self._receive(STARTUP_SECONDS)

    def _receive(self, seconds: float):
        if not self._conn.poll(seconds):
            raise TimeoutError
        return self._conn.recv()

    def _call(self, path: Path, start: int | None, stop: int | None):
        try:
            if self._process is None or not self._process.is_alive():
                self.close()
                self._start()
            self._conn.send((str(path), start, stop))
            ok, value = self._receive(self.timeout_seconds)
        except (EOFError, OSError) as error:  # TimeoutError is an OSError
            self.close()
            raise PdfTimeout from error
        if not ok:
            raise BadPdf(value)
        return value
