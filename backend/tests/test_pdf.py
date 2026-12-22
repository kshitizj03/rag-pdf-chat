import os
import signal
import threading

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


def test_password_protected(reader, pdf_file):
    from app.pdf import BadPdf

    with pymupdf.open() as doc:
        doc.new_page()
        path = pdf_file(doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="secret"))
    with pytest.raises(BadPdf) as error:
        reader.page_count(path)
    assert error.value.reason == "This PDF is password-protected."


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
