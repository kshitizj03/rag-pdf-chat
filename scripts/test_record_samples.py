"""python -m unittest discover scripts"""

import contextlib
import io
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import record_samples

REPORT = {"id": "d1", "filename": "3M_2018_10K.pdf", "status": "ready", "shared": True}
BOX = [0.1, 0.2, 0.3, 0.25]
QUESTIONS = [("Capex?", ["3M 2018"], "4.8%"), ("Tesla?", [], "don't say")]


def citation(**change):
    return {
        "type": "citation",
        "number": 1,
        "document_id": "d1",
        "filename": "3M_2018_10K.pdf",
        "page": 39,
        "passage": 2,
        "pieces": ["Total", "1,577"],
        "found": True,
    } | change


def answer(text, *citations, declined=False, **problems):
    return [
        {"type": "trace", "question": "?", "hits": [], "ms": {}},
        {"type": "token", "text": text},
        *citations,
        {"type": "sentence", "no_source": False, "numbers": []} | problems,
        {"type": "done", "declined": declined, "ms": {"first_token": 1, "total": 2}},
    ]


class StandIn(BaseHTTPRequestHandler):
    """Answers like the API."""

    def log_message(self, *_):
        pass

    def reply(self, body, status=200):
        self.send_response(status)
        self.end_headers()
        self.wfile.write(body if isinstance(body, bytes) else json.dumps(body).encode())

    def do_GET(self):
        self.answer(None)

    def do_POST(self):
        self.answer(json.loads(self.rfile.read(int(self.headers["Content-Length"] or 0)) or "{}"))

    def answer(self, body):
        self.server.seen.append((self.command, self.path, body))
        if self.path == "/api/visitors":
            return self.reply({"token": "t"})
        if self.headers["Authorization"] != "Bearer t":
            return self.reply({"detail": "Missing or unknown token."}, 401)
        if self.path == "/api/documents":
            return self.reply(self.server.documents)
        if self.path == "/api/questions":
            events = [dict(event) for event in self.server.answers[body["question"]]]
            lines = [f"event: {event.pop('type')}\ndata: {json.dumps(event)}\n\n" for event in events]
            return self.reply("".join(lines).encode())
        if self.path.endswith("/boxes"):
            return self.reply({"boxes": self.server.boxes})
        self.reply(b"png of " + self.path.encode())


class RecordSamples(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.out = Path(folder.name)
        (self.out / "old-1.png").write_bytes(b"old")
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), StandIn)
        self.server.seen, self.server.boxes = [], [BOX]
        self.server.documents = [REPORT, REPORT | {"id": "mine", "shared": False}]
        self.server.answers = {
            "Capex?": answer("It was 4.8%", citation(), citation(number=2, pieces=["Total"])),
            "Tesla?": answer("The documents don't say.", declined=True),
        }
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def record(self):
        api = f"http://127.0.0.1:{self.server.server_port}"
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            done = record_samples.record(api, "a-model", self.out, QUESTIONS)
        self.printed = printed.getvalue()
        return done

    def test_writes_the_servers_events_with_the_pages_they_cite(self):
        self.assertTrue(self.record())
        capex, tesla = json.loads((self.out / "index.json").read_text("utf-8"))
        self.assertEqual(
            {key: capex[key] for key in ("id", "question", "documents", "model")},
            {"id": "1", "question": "Capex?", "documents": ["3M 2018"], "model": "a-model"},
        )
        self.assertRegex(capex["recorded_on"], r"^\d{4}-\d\d-\d\d$")
        recorded = {"image": "/samples/3M_2018_10K-39.png", "boxes": [BOX]}
        expected = self.server.answers["Capex?"]
        self.assertEqual(
            capex["events"],
            [e | {"recorded": recorded} if e["type"] == "citation" else e for e in expected],
        )
        self.assertEqual(tesla["events"], self.server.answers["Tesla?"])
        image = self.out / "3M_2018_10K-39.png"
        self.assertEqual(image.read_bytes(), b"png of /api/documents/d1/pages/39.png")
        self.assertFalse((self.out / "old-1.png").exists())

        asked = [body for _, path, body in self.server.seen if path == "/api/questions"]
        self.assertEqual(asked[0], {"question": "Capex?", "history": [], "document_ids": ["d1"]})
        boxes = [body for _, path, body in self.server.seen if path.endswith("/pages/39/boxes")]
        self.assertEqual(boxes[0], {"passage": 2, "pieces": ["Total", "1,577"]})
        images = [path for _, path, _ in self.server.seen if path.endswith("/39.png")]
        self.assertEqual(len(images), 1)  # two quotes of one page

    def test_keeps_the_old_samples_if_an_answer_is_not_clean(self):
        error = {"type": "error", "detail": "Away.", "request_id": "r"}
        for name, events in {
            "wrong": answer("It was 5%", citation()),
            "lost quote": answer("It was 4.8%", citation(), citation(found=False)),
            "no quote": answer("It was 4.8%"),
            "no source": answer("It was 4.8%", citation(), no_source=True),
            "unknown number": answer("It was 4.8%", citation(), numbers=["4.8"]),
            "declined": answer("It was 4.8%", citation(), declined=True),
            "broken off": [*answer("It was 4.8%", citation())[:-1], error],
        }.items():
            with self.subTest(name):
                self.server.answers["Capex?"] = events
                self.assertFalse(self.record())
                self.assertIn("NOT RECORDED", self.printed)
                self.assertEqual([path.name for path in self.out.iterdir()], ["old-1.png"])

    def test_a_quote_without_a_place_on_its_page_is_not_clean(self):
        self.server.boxes = []
        self.assertFalse(self.record())
        self.assertEqual([path.name for path in self.out.iterdir()], ["old-1.png"])

    def test_deletes_old_pages_only_after_the_new_samples_are_written(self):
        (self.out / "index.json").mkdir()  # so that writing it fails
        with self.assertRaises(OSError):
            self.record()
        self.assertTrue((self.out / "old-1.png").exists())
        self.assertTrue((self.out / "3M_2018_10K-39.png").exists())


if __name__ == "__main__":
    unittest.main()
