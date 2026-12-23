"""PDFs come from strangers, so they are only ever opened in a child process that can be killed."""

import math
import multiprocessing
import signal
import threading
from pathlib import Path
from typing import NoReturn

# importing pymupdf takes about 5 s on the live host, so a new child gets its own, longer limit
STARTUP_SECONDS = 60
# Address space limit for the child: a small file must not eat a 512 MB host, where the API and the
# worker have one each. Real memory runs about 40 MB below it, and the largest filing we use needs
# 117 MB.
MEMORY_LIMIT_BYTES = 192 * 1024 * 1024
# drawn pages: sharp enough to read, and no side so long that a huge page fills the memory
DPI = 130
MAX_SIDE = 1600
# for one call: the worker holds and splits it all. The densest ten pages of our filings have 66,000
MAX_CHARACTERS = 300_000
# one page's words, joined: more than a printed page holds, and searching keeps what it was given.
# A page with more has nothing to search
MAX_PAGE_TEXT = 50_000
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


class _TooMuchText(Exception):
    pass


# the operations of the child. Each gets the open document; pages are counted from 0 by
# _read_pages and from 1 by the two below it, which answer None for a page that isn't there


def _shown_textpage(page, flags: int):
    """The page's text placed, and so read, as the page is shown. /Rotate alone leaves it sideways.

    Not remove_rotation(): that rewrites the page and drops its crop box.
    """
    return page.get_textpage(clip=page.rect, flags=flags, matrix=page.rotation_matrix)


def _on_page(position: float) -> float:
    """A word cut by the edge of the page reaches past it."""
    return min(max(position, 0.0), 1.0)


def _page_count(doc) -> int:
    return doc.page_count


def _read_pages(doc, start: int, stop: int) -> list[str]:
    import pymupdf

    texts, total = [], 0
    for i in range(start, stop):
        page = doc[i]
        shown = _shown_textpage(page, pymupdf.TEXTFLAGS_TEXT)
        texts.append(_clean(page.get_text("text", sort=True, textpage=shown)))
        total += len(texts[-1])
        if total > MAX_CHARACTERS:
            raise _TooMuchText
    return texts


def _page_png(doc, number: int) -> bytes | None:
    import pymupdf

    if not 1 <= number <= doc.page_count:
        return None
    page = doc[number - 1]
    zoom = min(DPI / 72, MAX_SIDE / max(page.rect.width, page.rect.height))
    return page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False).tobytes("png")


def _page_words(doc, number: int) -> list[tuple[float, float, float, float, str]] | None:
    import pymupdf

    if not 1 <= number <= doc.page_count:
        return None
    page = doc[number - 1]
    width, height = page.rect.width, page.rect.height
    words, length = [], -1  # of the words with one character between each
    shown = _shown_textpage(page, pymupdf.TEXTFLAGS_WORDS)
    for x0, y0, x1, y1, word, *_ in page.get_text("words", sort=True, textpage=shown):
        word = _clean(word)
        length += len(word) + 1
        if length > MAX_PAGE_TEXT:
            return []
        box = (x0 / width, y0 / height, x1 / width, y1 / height)
        words.append((*map(_on_page, box), word))
    return words


_OPERATIONS = {
    "page_count": _page_count,
    "read_pages": _read_pages,
    "page_png": _page_png,
    "page_words": _page_words,
}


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
            operation, path, arguments, timeout = conn.recv()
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
                    else:
                        reply = True, _OPERATIONS[operation](doc, *arguments)
            except _TooMuchText:
                reply = False, TOO_MUCH_TEXT
            except Exception:  # includes running into the memory limit
                reply = False, UNREADABLE
            pymupdf.TOOLS.reset_mupdf_warnings()  # kept even when not displayed
            # decoded images and fonts would stay and count against the next file's memory
            pymupdf.TOOLS.store_shrink(100)
            conn.send(reply)  # can block too: the pipe holds only a part of a page image
            signal.alarm(0)
    except (EOFError, OSError):  # the parent is gone, or the file could not be opened
        pass


class PdfReader:
    """One reused child. Not thread safe, except kill(): make one call at a time."""

    def __init__(self, timeout_seconds: float):
        self.timeout_seconds = timeout_seconds
        self._process = None
        self._conn = None

    def page_count(self, path: Path) -> int:
        return self._call("page_count", path)

    def read_pages(self, path: Path, start: int, stop: int) -> list[str]:
        return self._call("read_pages", path, start, stop)

    def page_png(self, path: Path, page: int) -> bytes | None:
        """`page` counts from 1. None if there is no such page."""
        return self._call("page_png", path, page)

    def page_words(self, path: Path, page: int) -> list[tuple] | None:
        """Each word with its box, as fractions of the page as it is shown, in reading order.

        `page` counts from 1. None if there is no such page.
        """
        return self._call("page_words", path, page)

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

    def start(self) -> None:
        """Start the child if none is running, as every call does. Raises PdfTimeout."""
        if self._process is not None and self._process.is_alive():
            return
        self.close()
        try:
            context = multiprocessing.get_context("spawn")
            self._conn, child_end = context.Pipe()
            process = context.Process(target=_serve, args=(child_end,), daemon=True)
            process.start()
            self._process = process
            child_end.close()
            self._receive(STARTUP_SECONDS)
        except BaseException as error:
            self._give_up(error)

    def _give_up(self, error: BaseException) -> NoReturn:
        """The child may still answer, and the next call would take that for its own answer."""
        self.close()
        if isinstance(error, (EOFError, OSError)):
            raise PdfTimeout from error
        raise error

    def _receive(self, seconds: float):
        # recv() waits without a limit once an answer has begun. Killing the child ends it: EOFError
        timer = threading.Timer(seconds, self._process.kill)
        timer.start()
        try:
            return self._conn.recv()
        finally:
            timer.cancel()

    def _call(self, operation: str, path: Path, *arguments):
        self.start()
        try:
            self._conn.send((operation, str(path), arguments, self.timeout_seconds))
            ok, value = self._receive(self.timeout_seconds)
        except BaseException as error:
            self._give_up(error)
        if not ok:
            if value != PASSWORD_PROTECTED:
                # the child may still hold most of its memory limit and fail a good file with it.
                # Closed here: a child that exits by itself could race with the next call
                self.close()
            raise BadPdf(value)
        return value
