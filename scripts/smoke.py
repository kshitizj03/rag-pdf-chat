"""Asks one question on the running site and requires an answer with a checked quote.

    python scripts/smoke.py API_URL SITE_URL

The first thing that is wrong is printed in one line, and the exit code is 1.
"""

import argparse
import json
import sys
import time
from http.client import HTTPException
from urllib.request import Request, build_opener, install_opener, urlopen

from record_samples import Api, _events

HEALTH_SECONDS = 180  # a server that was asleep has to start
REPORTS = [
    "3M_2018_10K.pdf",
    "APPLE_2022_10K.pdf",
    "MICROSOFT_2023_10K.pdf",
    "NETFLIX_2022_10K.pdf",
    "NIKE_2021_10K.pdf",
]
QUESTION = "What was 3M's capital spending as a percentage of net sales in 2018?"


def _wait_for_health(api: str, site: str, seconds: float) -> float:
    """How long it took."""
    request = Request(f"{api}/api/health", headers={"Origin": site})
    started = time.monotonic()
    while True:
        try:
            with urlopen(request, timeout=30) as reply:
                allowed = reply.headers["Access-Control-Allow-Origin"]
            break
        except (OSError, HTTPException) as error:
            if time.monotonic() - started >= seconds:
                sys.exit(f"The API didn't answer within {seconds} s: {error}")
            time.sleep(2)
    if allowed != site:  # then every browser refuses its answers
        sys.exit(f"The API's SITE_ORIGIN isn't {site}")
    return time.monotonic() - started


def check(api_url: str, site_url: str, seconds: float = HEALTH_SECONDS) -> None:
    api_url, site_url = api_url.rstrip("/"), site_url.rstrip("/")
    waited = _wait_for_health(api_url, site_url, seconds)
    print(f"The API answered after {waited:.0f} s", flush=True)
    api = Api(api_url)
    ready = {
        document["filename"]: document["id"]
        for document in json.loads(api.call("/api/documents"))
        if document["shared"] and document["status"] == "ready"
    }
    if missing := [name for name in REPORTS if name not in ready]:
        sys.exit(f"Not among the shared reports that are ready: {', '.join(missing)}")

    ids = [ready[name] for name in REPORTS]
    body = {"question": QUESTION, "history": [], "document_ids": ids}
    events = _events(api.call("/api/questions", body).decode())
    end = events[-1]
    if end["type"] != "done":
        sys.exit(f"The answer broke off: {end.get('detail', 'no last event')}")
    if end["declined"]:
        sys.exit("The question was declined")
    found = [event for event in events if event["type"] == "citation" and event["found"]]
    if not found:
        sys.exit("No quote of the answer was found in the reports")

    quote = found[0]
    page = f"/api/documents/{quote['document_id']}/pages/{quote['page']}"
    if not api.call(f"{page}.png").startswith(b"\x89PNG\r\n\x1a\n"):
        sys.exit("The page image isn't a PNG")
    place = {"passage": quote["passage"], "pieces": quote["pieces"]}
    if not json.loads(api.call(f"{page}/boxes", place))["boxes"]:
        sys.exit("The quote has no place on its page")

    with urlopen(site_url, timeout=30) as reply:
        policies = reply.headers.get_all("Content-Security-Policy", [])
    if not any("frame-ancestors 'none'" in policy for policy in policies):
        sys.exit("The site has no frame-ancestors header")
    print(f"All good: a checked quote from {quote['filename']}, page {quote['page']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("api_url")
    parser.add_argument("site_url")
    arguments = parser.parse_args()
    # Cloudflare can refuse the name that Python gives itself
    opener = build_opener()
    opener.addheaders = [("User-Agent", "ask-and-cite-smoke")]
    install_opener(opener)
    try:
        check(arguments.api_url, arguments.site_url)
    except (OSError, HTTPException, LookupError, ValueError) as error:
        sys.exit(f"{type(error).__name__}: {error}")
