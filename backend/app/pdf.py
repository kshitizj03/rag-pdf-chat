"""PDFs come from strangers, so they are only ever opened in a child process that can be killed."""

import math
import multiprocessing
import signal
from pathlib import Path

# importing pymupdf takes about 5 s on the live host, so a new child gets its own, longer limit
STARTUP_SECONDS = 60
# Address space limit for the child: a small file must not eat a 512 MB host. Real memory runs about
# 40 MB below it, and the largest filing we use needs 110 MB.
MEMORY_LIMIT_BYTES = 256 * 1024 * 1024
# for one call: the worker holds and splits it all. The densest ten pages of our filings have 66,000
MAX_CHARACTERS = 300_000
UNREADABLE = "This PDF could not be read."
PASSWORD_PROTECTED = "This PDF is password-protected."
TOO_MUCH_TEXT = "This PDF has too much text."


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
    import resource  # not on Windows, and only the child needs it

    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT_BYTES, MEMORY_LIMIT_BYTES))
    import pymupdf  # only the child pays for it

    # they quote the document, and the child prints to the worker's log
    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)
    try:
        conn.send("ready")
        while True:
            path, start, stop, timeout = conn.recv()
            # if the parent dies it can't kill a child stuck in the parser; SIGALRM's default does
            signal.alarm(math.ceil(timeout) + 1)
            # missing file or no free descriptor: not the PDF's fault, so let it end the child
            open(path, "rb").close()
            try:
                with pymupdf.open(path, filetype="pdf") as doc:
                    if doc.needs_pass:
                        reply = False, PASSWORD_PROTECTED
                    elif not doc.is_pdf:  # filetype is only a hint, images open too
                        reply = False, UNREADABLE
                    elif start is None:
                        reply = True, doc.page_count
                    else:
                        texts, total = [], 0
                        for i in range(start, stop):
                            texts.append(_clean(doc[i].get_text("text", sort=True)))
                            total += len(texts[-1])
                            if total > MAX_CHARACTERS:
                                break
                        reply = (False, TOO_MUCH_TEXT) if total > MAX_CHARACTERS else (True, texts)
            except Exception:  # includes running into the memory limit
                reply = False, UNREADABLE
            signal.alarm(0)
            pymupdf.TOOLS.reset_mupdf_warnings()  # kept even when not displayed
            conn.send(reply)
    except (EOFError, OSError):  # the parent is gone, or the file could not be opened
        pass


class PdfReader:
    """One reused child. Not thread safe, except kill(): make one call at a time."""

    def __init__(self, timeout_seconds: float):
        self.timeout_seconds = timeout_seconds
        self._process = None
        self._conn = None

    def page_count(self, path: Path) -> int:
        return self._call(path, None, None)

    def read_pages(self, path: Path, start: int, stop: int) -> list[str]:
        return self._call(path, start, stop)

    def kill(self) -> None:
        """End a call that another thread is waiting in. It raises PdfTimeout there."""
        process = self._process  # the other thread may be clearing it
        if process is not None:
            process.kill()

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
            self._conn.send((str(path), start, stop, self.timeout_seconds))
            ok, value = self._receive(self.timeout_seconds)
        except (EOFError, OSError) as error:  # TimeoutError is an OSError
            self.close()
            raise PdfTimeout from error
        if not ok:
            if value != PASSWORD_PROTECTED:
                # the child may still hold most of its memory limit and fail a good file with it.
                # Closed here: a child that exits by itself could race with the next call
                self.close()
            raise BadPdf(value)
        return value
