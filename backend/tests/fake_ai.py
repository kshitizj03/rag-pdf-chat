"""A stand-in for Cloudflare Workers AI: embeddings and chat. Standard library only.

python -m tests.fake_ai --port N --delay S --fail-after N
    --chat-delay S --piece-delay S --chat-answer TEXT --chat-status CODE --cut

--delay is for embeddings, --fail-after counts every POST. Chat answers are streamed, a few words
per piece: --chat-delay waits before the first piece, --piece-delay between pieces, --cut drops
the connection halfway. GET /open (at the root) tells how many chat requests are still open.

Without --chat-answer: a prompt whose system message starts with "Rewrite the last question" is
answered with the text after its last "Last question: ", in upper case. Any other prompt is
answered with a citation of passage 1's first five words, or "The documents don't say." if the
prompt has no passages.
"""

import argparse
import hashlib
import itertools
import json
import re
import select
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PATH = re.compile(r"/accounts/[^/]+/ai/run/@cf/baai/bge-small-en-v1\.5$")


def vector(text: str) -> list[float]:
    return [byte / 255 - 0.5 for byte in hashlib.shake_256(text.encode()).digest(384)]


CHAT_PATH = re.compile(r"/v1/chat/completions$")


def answer(messages: list[dict]) -> str:
    system, prompt = messages[0]["content"], messages[-1]["content"]
    if system.startswith("Rewrite the last question"):
        return prompt.rsplit("Last question: ", 1)[-1].upper()
    if not prompt.startswith("Passages:\n[1] "):
        return "The documents don't say."
    first = re.split(r"\n\n(?:\[2\] |Question: )", prompt.split("\n", 2)[2])[0]
    return f'The documents say [1 "{" ".join(first.split()[:5])}"].'


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=0)  # 0 picks a free one
    parser.add_argument("--delay", type=float, default=0)
    parser.add_argument("--fail-after", type=int)
    parser.add_argument("--chat-delay", type=float, default=0)
    parser.add_argument("--piece-delay", type=float, default=0)
    parser.add_argument("--chat-answer")
    parser.add_argument("--chat-status", type=int)
    parser.add_argument("--cut", action="store_true")
    args = parser.parse_args()
    calls = itertools.count(1)
    open_chats = set()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            call = next(calls)
            chat = CHAT_PATH.search(self.path)
            if not chat:
                time.sleep(args.delay)
            texts = request.get("text", [])
            if not chat and not PATH.search(self.path):
                self.reply(404)
            elif not self.headers.get("Authorization", "").startswith("Bearer "):
                self.reply(401)
            elif args.fail_after is not None and call > args.fail_after:
                self.reply(429)
            elif chat and args.chat_status:
                self.reply(args.chat_status)
            elif chat and request.get("stream") is not True:
                self.reply(400)
            elif chat:
                open_chats.add(self)
                try:
                    self.stream(request["messages"])
                except ConnectionError:  # the client left
                    pass
                finally:
                    open_chats.discard(self)
            elif request.get("pooling") != "cls" or not 0 < len(texts) <= 100:
                self.reply(400)
            else:
                data = [vector(text) for text in texts]
                self.reply(200, {"shape": [len(data), 384], "data": data, "pooling": "cls"})

        def do_GET(self):
            if self.path == "/open":
                self.send_json(200, {"open": len(open_chats)})
            else:
                self.reply(404)

        def stream(self, messages):
            text = args.chat_answer if args.chat_answer is not None else answer(messages)
            pieces = re.findall(r"\s*(?:\S+\s*){1,3}", text)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()  # no length: the body ends when the connection does
            for number, piece in enumerate(pieces[: len(pieces) // 2] if args.cut else pieces):
                if not self.wait(args.piece_delay if number else args.chat_delay):
                    return
                self.event({"choices": [{"index": 0, "delta": {"content": piece}}]})
            if args.cut:
                return
            self.event({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
            prompt_tokens = sum(len(message["content"].split()) for message in messages)
            usage = {"prompt_tokens": prompt_tokens, "completion_tokens": len(text.split())}
            self.event({"choices": [], "usage": usage})
            self.wfile.write(b"data: [DONE]\n\n")

        def event(self, data):
            # raw characters, as a real provider may send them
            self.wfile.write(f"data: {json.dumps(data, ensure_ascii=False)}\n\n".encode())

        def wait(self, seconds) -> bool:
            """False if the client closed the connection: it has nothing else to send."""
            return not select.select([self.connection], [], [], seconds)[0]

        def reply(self, status, result=None):
            errors = [] if status == 200 else [{"code": status, "message": "fake error"}]
            body = {"result": result, "success": status == 200, "errors": errors, "messages": []}
            self.send_json(status, body)

        def send_json(self, status, body):
            content = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, *args):  # nobody reads the pipe
            pass

    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        print(f"ready {server.server_port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
