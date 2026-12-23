"""python -m unittest discover scripts"""

import contextlib
import io
import threading
import unittest
from http.server import ThreadingHTTPServer

import smoke
from test_record_samples import BOX, REPORT, StandIn, answer, citation

PNG = b"\x89PNG\r\n\x1a\n..."
REPORTS = [REPORT | {"id": f"d{n}", "filename": name} for n, name in enumerate(smoke.REPORTS, 1)]


class Live(StandIn):
    """The API and the site. `replies` holds what differs from the other stand-in."""

    def answer(self, body):
        if self.path not in self.server.replies:
            return super().answer(body)
        self.server.seen.append((self.command, self.path, body))
        status, body, headers = self.server.replies[self.path]
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)


class Smoke(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Live)
        self.address = f"http://127.0.0.1:{self.server.server_port}"
        self.server.seen, self.server.boxes = [], [BOX]
        self.server.documents = REPORTS
        self.server.answers = {smoke.QUESTION: answer("4.8%", citation(found=False), citation())}
        self.server.replies = {
            "/api/health": (200, b"{}", {"Access-Control-Allow-Origin": self.address}),
            "/api/documents/d1/pages/39.png": (200, PNG, {}),
            "/": (200, b"<html>", {"Content-Security-Policy": "frame-ancestors 'none'"}),
        }
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def check(self):
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            smoke.check(f"{self.address}/", f"{self.address}/", seconds=0)
        return printed.getvalue()

    def assert_fails(self, words):
        with self.assertRaises(SystemExit) as failure:
            self.check()
        self.assertIn(words, failure.exception.code)  # a text, with which Python exits with 1
        self.assertNotIn("\n", failure.exception.code)

    def test_a_site_that_works(self):
        self.assertRegex(self.check(), r"answered after \d+ s")
        [body] = [body for _, path, body in self.server.seen if path == "/api/questions"]
        ids = ["d1", "d2", "d3", "d4", "d5"]
        self.assertEqual(body, {"question": smoke.QUESTION, "history": [], "document_ids": ids})

    def test_what_is_wrong_with_the_api(self):
        allowed = {"Access-Control-Allow-Origin": "http://localhost:3000"}
        for words, path, reply in (
            ("didn't answer", "/api/health", (503, b"", {})),
            ("SITE_ORIGIN", "/api/health", (200, b"{}", allowed)),
            ("429", "/api/questions", (429, b'{"detail":\n"This demo has reached..."}', {})),
            ("502", "/api/visitors", (502, b"<html>\n\xff", {})),
            ("isn't a PNG", "/api/documents/d1/pages/39.png", (200, b"<html>", {})),
        ):
            with self.subTest(words):
                before = dict(self.server.replies)
                self.server.replies[path] = reply
                self.assert_fails(words)
                self.server.replies = before

    def test_a_report_that_is_missing(self):
        private = REPORTS[4] | {"shared": False}
        unread = REPORTS[4] | {"status": "processing"}
        for documents in (REPORTS[:4], [*REPORTS[:4], private], [*REPORTS[:4], unread]):
            with self.subTest(documents[4:]):
                self.server.documents = documents
                self.assert_fails("NIKE_2021_10K.pdf")

    def test_an_answer_that_is_not_checked(self):
        error = {"type": "error", "detail": "Away.", "request_id": "r"}
        for words, events in {
            "Away.": [*answer("4.8%", citation())[:-1], error],
            "broke off": answer("4.8%", citation())[:-1],
            "declined": answer("The documents don't say.", declined=True),
            "No quote": answer("4.8%", citation(found=False)),
        }.items():
            with self.subTest(words):
                self.server.answers = {smoke.QUESTION: events}
                self.assert_fails(words)

    def test_a_quote_without_a_place_on_its_page(self):
        self.server.boxes = []
        self.assert_fails("no place")

    def test_a_site_without_its_headers(self):
        self.server.replies["/"] = (200, b"<html>", {})
        self.assert_fails("frame-ancestors")


if __name__ == "__main__":
    unittest.main()
