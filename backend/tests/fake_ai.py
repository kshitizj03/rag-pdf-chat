"""A stand-in for Cloudflare Workers AI, embeddings only. Standard library only.

python -m tests.fake_ai --port N --delay S --fail-after N
"""

import argparse
import hashlib
import itertools
import json
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PATH = re.compile(r"/accounts/[^/]+/ai/run/@cf/baai/bge-small-en-v1\.5$")


def vector(text: str) -> list[float]:
    return [byte / 255 - 0.5 for byte in hashlib.shake_256(text.encode()).digest(384)]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=0)  # 0 picks a free one
    parser.add_argument("--delay", type=float, default=0)
    parser.add_argument("--fail-after", type=int)
    args = parser.parse_args()
    calls = itertools.count(1)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            call = next(calls)
            time.sleep(args.delay)
            texts = request.get("text", [])
            if not PATH.search(self.path):
                self.reply(404)
            elif not self.headers.get("Authorization", "").startswith("Bearer "):
                self.reply(401)
            elif args.fail_after is not None and call > args.fail_after:
                self.reply(429)
            elif request.get("pooling") != "cls" or not 0 < len(texts) <= 100:
                self.reply(400)
            else:
                data = [vector(text) for text in texts]
                self.reply(200, {"shape": [len(data), 384], "data": data, "pooling": "cls"})

        def reply(self, status, result=None):
            errors = [] if status == 200 else [{"code": status, "message": "fake error"}]
            body = {"result": result, "success": status == 200, "errors": errors, "messages": []}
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
