import os
import signal
import threading
import time
import zlib

import pymupdf
import pytest
from pdfs import make_pdf


@pytest.fixture
def reader():
    from app.pdf import PdfReader

    reader = PdfReader(timeout_seconds=2)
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
    reader._conn.send((str(fifo), None, None, 1))
    reader._conn.close()  # the worker is gone, so nobody will kill the child
    reader._process.join(10)
    assert reader._process.exitcode == -signal.SIGALRM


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
