"""Records the answers to the sample questions, with the pages they cite, for the start screen.

    python scripts/record_samples.py --model NAME

It asks the running app, which needs the example reports (python -m app.demo). Nothing is written
unless every answer is right and every quote was found. NAME is only noted down: the API doesn't
tell which model answers.
"""

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

SAMPLES = Path(__file__).parent.parent / "frontend/public/samples"
# the question, the reports named beside it, and what a right answer contains
QUESTIONS = [
    ("What was 3M's capital spending as a percentage of net sales in 2018?", ["3M 2018"], "4.8%"),
    (
        "Did Apple in 2022 or Microsoft in 2023 spend more on research and development?",
        ["Apple 2022", "Microsoft 2023"],
        "Microsoft spent more",
    ),
    ("How does Netflix want to deal with account sharing?", ["Netflix 2022"], "multi-household"),
    ("How many people does Nike employ?", ["Nike 2021"], "73,300"),
    ("What was Tesla's revenue in 2022?", [], "The documents don't say."),
]


class Api:
    def __init__(self, address: str):
        self._address, self._headers = address, {}
        token = json.loads(self.call("/api/visitors", {}))["token"]
        self._headers = {"Authorization": f"Bearer {token}"}

    def call(self, path: str, body: dict | None = None) -> bytes:
        """A POST if there is a body."""
        data = None if body is None else json.dumps(body).encode()
        headers = self._headers | {"Content-Type": "application/json"}
        try:
            with urlopen(Request(self._address + path, data, headers), timeout=180) as response:
                return response.read()
        except HTTPError as error:
            detail = " ".join(error.read().decode(errors="replace").split())  # one line
            sys.exit(f"{path} returned {error.code}: {detail[:300]}")


def _events(stream: str) -> list[dict]:
    events = []
    for block in stream.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines())
        events.append({"type": fields["event"], **json.loads(fields["data"])})
    return events


def _problems(events: list[dict], documents: list[str], right: str) -> list[str]:
    citations = [event for event in events if event["type"] == "citation"]
    sentences = [event for event in events if event["type"] == "sentence"]
    text = "".join(event["text"] for event in events if event["type"] == "token")
    end = events[-1]
    checks = {
        "it broke off": end["type"] != "done",
        f"{right!r} is missing": right not in text,
        "it was declined, or not": end.get("declined") != (not documents),
        "it has no quote": documents and not citations,
        "a quote was not found": not all(event["found"] for event in citations),
        "a sentence is marked": any(event["no_source"] or event["numbers"] for event in sentences),
        "a quote has no place on its page": any(
            event["found"] and not event["recorded"]["boxes"] for event in citations
        ),
    }
    return [problem for problem, true in checks.items() if true]


def record(address: str, model: str, out: Path, questions=QUESTIONS) -> bool:
    """False if an answer isn't good enough. Then the samples stay as they are."""
    api = Api(address)
    reports = [
        document["id"]
        for document in json.loads(api.call("/api/documents"))
        if document["shared"] and document["status"] == "ready"
    ]
    print(f"{len(reports)} example reports")
    samples, images, clean = [], {}, True
    for number, (question, documents, right) in enumerate(questions, 1):
        body = {"question": question, "history": [], "document_ids": reports}
        events = _events(api.call("/api/questions", body).decode())
        for event in events:
            if event["type"] != "citation" or not event["found"]:
                continue
            page = f"/api/documents/{event['document_id']}/pages/{event['page']}"
            name = re.sub(r"[^\w-]", "_", Path(event["filename"]).stem) + f"-{event['page']}.png"
            if name not in images:
                images[name] = api.call(f"{page}.png")
            quote = {"passage": event["passage"], "pieces": event["pieces"]}
            boxes = json.loads(api.call(f"{page}/boxes", quote))["boxes"]
            event["recorded"] = {"image": f"/samples/{name}", "boxes": boxes}

        print(f"\n{number}. {question}")
        print("".join(event["text"] for event in events if event["type"] == "token"))
        for event in events:
            if event["type"] == "citation":
                print(f"   {event['filename']}, page {event['page']}: {event['pieces']}")
        if problems := _problems(events, documents, right):
            clean = False
            print("   NOT RECORDED:", ", ".join(problems))
        samples.append(
            {
                "id": str(number),
                "question": question,
                "documents": documents,
                "recorded_on": date.today().isoformat(),
                "model": model,
                "events": events,
            }
        )
    if not clean:
        return False
    out.mkdir(parents=True, exist_ok=True)
    for name, image in images.items():
        (out / name).write_bytes(image)
    lines = ",\n".join(json.dumps(sample, ensure_ascii=False) for sample in samples)
    (out / "index.json").write_text(f"[\n{lines}\n]\n", encoding="utf-8", newline="\n")
    for page in out.glob("*.png"):  # last, so that a failure leaves no sample without its page
        if page.name not in images:
            page.unlink()
    print(f"\nWrote {len(samples)} samples and {len(images)} pages to {out}")
    return True


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="replace")  # an answer can have characters the console lacks
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", default="http://localhost:8000")
    parser.add_argument("--model", required=True)
    arguments = parser.parse_args()
    sys.exit(0 if record(arguments.api, arguments.model, SAMPLES) else 1)
