import os
import signal
import threading
import time
import zlib

import pymupdf
import pytest
from pdfs import ink, make_page, make_pdf


@pytest.fixture
def reader():
    from app.pdf import PdfReader

    reader = PdfReader(timeout_seconds=2)
    yield reader
    reader.close()


@pytest.fixture(scope="module")
def shared_child():
    from app.pdf import PdfReader

    reader = PdfReader(timeout_seconds=30)
    yield reader
    reader.close()


@pytest.fixture
def pdf_file(tmp_path):
    def make(data: bytes = make_pdf(["one", "two", "three"])):
        path = tmp_path / "a.pdf"
        path.write_bytes(data)
        return path

    return make


def test_reads_pages(reader, pdf_file):
    path = pdf_file()
    assert reader.page_count(path) == 3
    assert [text.strip() for text in reader.read_pages(path, 1, 3)] == ["two", "three"]


def test_table_row_stays_on_one_line(reader, pdf_file):
    with pymupdf.open() as doc:
        page = doc.new_page()
        for x, cell in [(72, "Revenue"), (250, "8,709"), (350, "7,500"), (450, "6,001")]:
            page.insert_text((x, 72), cell)
        path = pdf_file(doc.tobytes())
    [text] = reader.read_pages(path, 0, 1)
    assert text.split() == ["Revenue", "8,709", "7,500", "6,001"]
    assert len(text.strip().splitlines()) == 1


def test_unstorable_characters_are_removed():
    from app.pdf import _clean

    assert _clean("a\0b\ud800c é") == "abc é"


def test_text_in_parser_errors_is_not_printed(reader, pdf_file, capfd):
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), "real text")
        contents = page.get_contents()[0]
        unknown = b"".join(b"PatientJohnDoe%d\n" % n for n in range(100))
        doc.update_stream(contents, doc.xref_stream(contents) + b"\n" + unknown)
        path = pdf_file(doc.tobytes())
    capfd.readouterr()
    [text] = reader.read_pages(path, 0, 1)
    assert text.strip() == "real text"
    assert capfd.readouterr() == ("", "")  # the child inherits both from the worker


def test_password_protected(reader, pdf_file):
    from app.pdf import BadPdf

    with pymupdf.open() as doc:
        doc.new_page()
        data = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="secret")
    reader.page_count(pdf_file())
    pid = reader._process.pid
    with pytest.raises(BadPdf) as error:
        reader.page_count(pdf_file(data))
    assert error.value.reason == "This PDF is password-protected."
    reader.page_count(pdf_file())
    assert reader._process.pid == pid  # nothing went wrong in the child, so it is kept


def test_damaged_file(reader, pdf_file):
    from app.pdf import BadPdf

    path = pdf_file(b"%PDF-1.7 garbage")
    for call in (lambda: reader.page_count(path), lambda: reader.read_pages(path, 0, 1)):
        with pytest.raises(BadPdf) as error:
            call()
        assert error.value.reason == "This PDF could not be read."
    assert reader.page_count(pdf_file()) == 3


def test_timeout_then_recovers(reader, pdf_file):
    from app.pdf import PdfTimeout

    path = pdf_file()
    reader.page_count(path)
    hung = reader._process.pid
    os.kill(hung, signal.SIGSTOP)  # alive but never answers, like a file that hangs the parser
    with pytest.raises(PdfTimeout):
        reader.page_count(path)
    assert reader.page_count(path) == 3
    with pytest.raises(ProcessLookupError):
        os.kill(hung, 0)


def test_child_dying_during_a_call(reader, pdf_file):
    from app.pdf import PdfTimeout

    path = pdf_file()
    reader.page_count(path)
    reader.timeout_seconds = 30
    pid = reader._process.pid
    os.kill(pid, signal.SIGSTOP)
    threading.Timer(0.5, os.kill, (pid, signal.SIGKILL)).start()
    with pytest.raises(PdfTimeout):
        reader.page_count(path)
    assert reader.page_count(path) == 3


def test_killed_child_recovers(reader, pdf_file):
    path = pdf_file()
    reader.page_count(path)
    os.kill(reader._process.pid, signal.SIGKILL)
    reader._process.join()
    assert reader.page_count(path) == 3


def test_child_exits_when_the_pipe_closes(reader, pdf_file):
    reader.page_count(pdf_file())
    reader._conn.close()  # what the child sees when the worker is killed
    reader._process.join(5)
    assert reader._process.exitcode == 0


def test_too_much_memory_is_a_bad_pdf(reader, pdf_file):
    from app.pdf import BadPdf

    # 2 KB on disk, 20 MB of text operators once inflated: reading it needs far more than the limit
    content = b"BT /helv 1 Tf 72 700 Td\n" + (b"(" + b"a" * 1000 + b") Tj\n") * 20_000 + b"ET"
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), "x")
        xref = page.get_contents()[0]
        doc.update_stream(xref, zlib.compress(zlib.compress(content)), compress=False)
        doc.xref_set_key(xref, "Filter", "[/FlateDecode /FlateDecode]")
        data = doc.tobytes()
    assert len(data) < 5000
    reader.timeout_seconds = 30
    reader.page_count(pdf_file())
    pid = reader._process.pid
    with pytest.raises(BadPdf) as error:
        reader.read_pages(pdf_file(data), 0, 1)
    assert error.value.reason == "This PDF could not be read."
    assert reader.page_count(pdf_file()) == 3
    # the old child could still hold most of its limit and fail the next heavy file
    assert reader._process.pid != pid


def test_too_much_text_in_one_call(reader, pdf_file):
    from app.pdf import BadPdf

    text = "\n".join(["word " * 100] * 380)
    with pymupdf.open() as doc:
        for _ in range(2):  # about 174,000 characters each, so only both together are too many
            doc.new_page().insert_text((10, 50), text, fontsize=1, lineheight=1.5)
        path = pdf_file(doc.tobytes(deflate=True))
    reader.timeout_seconds = 60
    reader.page_count(path)
    pid = reader._process.pid
    with pytest.raises(BadPdf) as error:
        reader.read_pages(path, 0, 2)
    assert error.value.reason == "This PDF has too much text."
    reader.page_count(path)
    assert reader._process.pid != pid  # the old child could still hold all that text


def test_stuck_child_ends_itself(reader, pdf_file, tmp_path):
    reader.page_count(pdf_file())
    fifo = tmp_path / "stuck"
    os.mkfifo(fifo)  # opening it blocks forever
    reader._conn.send(("page_count", str(fifo), (), 1))
    reader._conn.close()  # the worker is gone, so nobody will kill the child
    reader._process.join(10)
    assert reader._process.exitcode == -signal.SIGALRM


def make_noise_pdf():
    """One page whose picture takes megabytes, so the child can't send it without a reader."""
    noise = pymupdf.Pixmap(pymupdf.csRGB, 1000, 1000, os.urandom(3_000_000), False)
    with pymupdf.open() as doc:
        page = doc.new_page(width=1000, height=1000)
        page.insert_image(page.rect, pixmap=noise)
        return doc.tobytes()


def test_a_reply_that_stops_halfway_ends_the_call(reader, pdf_file, monkeypatch):
    from app.pdf import PdfTimeout

    path = pdf_file(make_noise_pdf())
    reader.page_count(path)
    pid = reader._process.pid
    receive = type(reader._conn).recv

    def stop_first(conn):
        assert conn.poll(10)  # the answer has begun, and is larger than what the pipe holds
        os.kill(pid, signal.SIGSTOP)
        return receive(conn)

    rescue = threading.Timer(10, os.kill, (pid, signal.SIGKILL))  # so that a failure ends too
    rescue.start()
    started = time.monotonic()
    with monkeypatch.context() as patch, pytest.raises(PdfTimeout):
        patch.setattr(type(reader._conn), "recv", stop_first)
        reader.page_png(path, 1)
    assert time.monotonic() - started < reader.timeout_seconds + 2
    rescue.cancel()
    assert reader.page_count(path) == 1


@pytest.mark.parametrize("running", [True, False], ids=["call", "start"])
def test_an_answer_that_was_not_taken_is_not_the_next_ones(reader, tmp_path, monkeypatch, running):
    paths = [tmp_path / name for name in ("a.pdf", "b.pdf")]
    for path, text in zip(paths, ("of A", "of B"), strict=True):
        path.write_bytes(make_pdf([text]))
    if running:
        reader.start()

    def no_threads_left(timer):
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as patch, pytest.raises(RuntimeError):
        patch.setattr(threading.Timer, "start", no_threads_left)
        reader.read_pages(paths[0], 0, 1)

    assert [text.strip() for text in reader.read_pages(paths[1], 0, 1)] == ["of B"]


def test_child_ends_itself_when_nobody_takes_its_answer(reader, pdf_file):
    path = pdf_file(make_noise_pdf())
    reader.page_count(path)
    reader._conn.send(("page_png", str(path), (1,), 1))
    reader._process.join(10)
    assert reader._process.exitcode == -signal.SIGALRM


def test_child_started_ahead_is_the_one_that_works(reader, pdf_file):
    reader.start()
    pid = reader._process.pid
    reader.start()
    assert reader.page_count(pdf_file()) == 3
    assert reader._process.pid == pid


def test_idle_child_is_not_ended(reader, pdf_file):
    reader.timeout_seconds = 0.5
    path = pdf_file()
    reader.page_count(path)
    pid = reader._process.pid
    time.sleep(2.5)  # longer than the child's alarm for that call
    reader.page_count(path)
    assert reader._process.pid == pid


def test_missing_file_is_worth_retrying(reader, pdf_file, tmp_path):
    from app.pdf import PdfTimeout

    with pytest.raises(PdfTimeout):
        reader.page_count(tmp_path / "gone.pdf")
    assert reader.page_count(pdf_file()) == 3


def test_not_a_pdf(reader, pdf_file):
    from app.pdf import BadPdf

    png = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 10, 10), False).tobytes("png")
    with pytest.raises(BadPdf) as error:
        reader.page_count(pdf_file(png))
    assert error.value.reason == "This PDF could not be read."


def png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return int.from_bytes(data[16:20]), int.from_bytes(data[20:24])


def test_page_image_is_at_130_dpi(shared_child, pdf_file):
    width, height = png_size(shared_child.page_png(pdf_file(), 1))
    assert abs(width - 595 * 130 / 72) < 1
    assert abs(height - 842 * 130 / 72) < 1


@pytest.mark.parametrize("size", [(14_400, 14_400), (14_400, 100), (100, 14_400)])
def test_large_page_image_has_no_side_over_1600(shared_child, pdf_file, size):
    path = pdf_file(make_page([(50, 50, "x")], size=size))
    assert max(png_size(shared_child.page_png(path, 1))) == 1600


@pytest.mark.parametrize("page", [0, -1, 4, 9999])
def test_no_such_page(shared_child, pdf_file, page):
    path = pdf_file()
    assert shared_child.page_png(path, page) is None
    assert shared_child.page_words(path, page) is None


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_words_are_where_they_are_shown(shared_child, pdf_file, rotation):
    # written out of reading order, the last two in one line with slightly different heights
    words = [(300, 400, "cherry"), (72, 101, "apple"), (200, 100, "banana")]
    path = pdf_file(make_page(words, rotation))
    found = shared_child.page_words(path, 1)
    assert [word[4] for word in found] == ["apple", "banana", "cherry"]
    as_read = sorted(words, key=lambda w: w[2])  # the texts happen to be in that order
    for (x0, y0, x1, y1, text), (x, y, _) in zip(found, as_read, strict=True):
        length = pymupdf.get_text_length(text)
        assert x0 == pytest.approx(x / 595, abs=0.01)
        assert x1 == pytest.approx((x + length) / 595, abs=0.01)
        assert y0 == pytest.approx((y - 11) / 842, abs=0.01)
        assert y1 == pytest.approx((y + 3) / 842, abs=0.01)


def test_a_page_with_too_much_text_has_nothing_to_search(reader, pdf_file):
    with pymupdf.open() as doc:
        page = doc.new_page()
        text = "\n".join(["word " * 100] * 800)  # 400,000 characters
        page.insert_text((10, 10), text, fontsize=1, lineheight=1.0)
        path = pdf_file(doc.tobytes(deflate=True))
    reader.page_count(path)
    pid = reader._process.pid
    assert reader.page_words(path, 1) == []
    assert reader.page_count(path) == 1
    assert reader._process.pid == pid  # nothing went wrong


TABLE = [
    (x, y, cell)
    for y, row in [
        (100, ("Segment", "2021", "2020")),
        (120, ("Total Company", "1,577", "1,420")),
        (140, ("Health Care", "310", "295")),
    ]
    for x, cell in zip((72, 250, 350), row, strict=True)
]


@pytest.mark.parametrize("rotation", [90, 180, 270])
def test_rotated_table_reads_row_by_row(shared_child, pdf_file, rotation):
    [upright] = shared_child.read_pages(pdf_file(make_page(TABLE)), 0, 1)
    path = pdf_file(make_page(TABLE, rotation))
    [text] = shared_child.read_pages(path, 0, 1)
    assert [line.split() for line in text.splitlines() if line] == [
        ["Segment", "2021", "2020"],
        ["Total", "Company", "1,577", "1,420"],
        ["Health", "Care", "310", "295"],
    ]
    assert text == upright
    # the highlight looks for words of the passage text among the word positions
    assert [word[4] for word in shared_child.page_words(path, 1)] == text.split()


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_words_of_a_cropped_page_are_where_the_picture_shows_them(shared_child, pdf_file, rotation):
    with pymupdf.open(stream=make_page([(200, 300, "Revenue")], rotation)) as doc:
        page = doc[0]
        page.set_cropbox(page.mediabox + (40, 60, -90, -30))
        path = pdf_file(doc.tobytes())
    [(x0, y0, x1, y1, word)] = shared_child.page_words(path, 1)
    assert word == "Revenue"
    assert shared_child.read_pages(path, 0, 1)[0].split() == ["Revenue"]
    left, right, top, bottom = ink(shared_child.page_png(path, 1))
    # the box has room above and below the letters, so only the sides are tight
    assert [x0, x1] == pytest.approx([left, right], abs=0.01)
    assert y0 - 0.005 <= top and bottom <= y1 + 0.005


def test_upright_page_reads_as_the_library_reads_it(shared_child, pdf_file):
    with pymupdf.open(stream=make_page(TABLE + [(72, 835, "below the crop")])) as doc:
        page = doc[0]
        page.set_cropbox(page.mediabox + (20, 30, -20, -40))
        expected = page.get_text("text", sort=True)
        path = pdf_file(doc.tobytes())
    assert shared_child.read_pages(path, 0, 1) == [expected]


def test_words_cut_by_the_page_edge_stay_on_the_page(shared_child, pdf_file):
    corners = [(-5, 6, "Topleft"), (575, 845, "Bottomright")]
    words = shared_child.page_words(pdf_file(make_page(corners)), 1)
    assert len(words) == 2
    assert all(0 <= value <= 1 for word in words for value in word[:4])
