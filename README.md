# Ask and Cite

Ask a question about a PDF and get an answer whose quotes are checked against the document. Click a source and the page
opens with the quoted words highlighted.

![An answer about 3M's 2018 annual report, with its sum, next to the page with the quoted row highlighted](docs/screenshot.png)

It works with any PDF that has text, up to 300 pages and 20 MB. Scanned pages without text are not supported. Annual
reports are the main example, because their answers are single figures in a hundred pages or more.

**Status:** it runs on your machine. A public demo and an accuracy benchmark come next. The plan, the design decisions and
the measurements so far are in [docs/DESIGN.md](docs/DESIGN.md).

## What is checked, and what isn't

The model must follow every claim with a short quote. The server checks each one while the answer is still streaming:

| Check | If it fails, the screen says |
|---|---|
| The quote is in the passage, word for word | "quote not found" |
| Every number is in a quote, in the question or in a checked sum | "1,234: not in a quote" |
| Every factual sentence has a source | "no source" |

A calculated figure shows its sum, and the server does the sum again, with its units and sign. To avoid false alarms, a
number in a file name or heading counts as known, and so does a year or date in the cited passage.

**A found quote doesn't prove the claim.** In the first test on annual reports, every quote was real, but one
answer gave the fourth quarter's margin as the whole year's. The highlighted page lets you catch that yourself. If the app
can't tell exactly where a quote stands on the page, it shows the page without a highlight and says so.

## Run it

You need Docker and one free API token. Uploading works without it, answers don't.

1. Get the code:

   ```bash
   git clone https://github.com/kshitizj03/rag-pdf-chat
   cd rag-pdf-chat
   cp .env.example .env
   ```

2. Fill in `.env`: the account ID of a free [Cloudflare](https://dash.cloudflare.com) account (no payment card needed) and an
   API token with the "Workers AI" permission. Or set `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` and `LLM_EXTRA_BODY={}` for
   another OpenAI-compatible API.
3. Start it, then open http://localhost:3000 and upload a PDF:

   ```bash
   docker compose up --build -d
   ```

The first upload also downloads the embedding model, which runs on your machine. Only the answer model is remote: it gets
your question, the ten passages found for it and, for a follow-up, the last few messages.

To add example reports, which every visitor can ask about and which never expire, put their PDFs in `filings/` and run
`docker compose run --rm --build -v "./filings://filings:ro" api sh -c "python -m app.demo /filings/*.pdf"`.

`docker compose down` stops everything and keeps your documents, `docker compose down -v` deletes them too.

## A worker can die halfway through

Kill a worker in the middle of a PDF and another one carries on from the last saved batch of pages.

Tried on 3M's 2018 annual report (160 pages) with two workers: the upload returned in 0.1 s, the working one was
killed with `SIGKILL` after 60 pages, the other took over when the 60-second lease ran out, and the document was ready
117 s after the upload. All 391 passages were identical to those from a fresh read of the PDF.

This test kills real worker processes and compares the result with an undisturbed run:

```bash
docker compose run --rm --build test tests/test_crash.py -v
```

Or by hand: upload a PDF of a hundred pages or more, and once the screen shows a page number:

```bash
docker compose kill worker
docker compose up -d worker
```

The page number stays where it was until the dead worker's lease runs out (up to 60 s), then continues from there.

## How it is built

```
React  ->  FastAPI: search -> model -> check quotes -> stream
              |
           Postgres (pgvector): PDFs, job state, passages, vectors
              |
           Worker: claim -> read 10 pages -> split -> embed -> save -> next 10
```

- **One Postgres** holds the vectors, the keyword index and the job queue. There is no Redis and no separate vector database.
- **Queue:** a worker claims a document with `FOR UPDATE SKIP LOCKED` and keeps renewing a lease on it. Each batch of passages is
  saved in one transaction with its progress, and every write checks the lease, so a worker that was only slow can't write
  after losing its claim.
- **Search:** vector search and keyword search, merged by reciprocal rank fusion. A passage never crosses a page, so its page
  number is always right.
- **PDFs** are only opened in a child process with a time limit and a memory limit. Nothing from their text is logged.
- **Visitors** have no accounts. A random token keeps their documents apart, and uploads expire after 24 hours.
- Python 3.12, FastAPI, psycopg 3 and plain SQL. React, TypeScript and Tailwind. The settings are in
  [backend/app/config.py](backend/app/config.py).

The tests run against a real Postgres with a stand-in for the model, so they need no API key:

```bash
docker compose run --rm --build test
```

v1, the earlier chat-with-a-PDF app, is on the [`v1`](https://github.com/kshitizj03/rag-pdf-chat/tree/v1) branch.

## Licence

[AGPL-3.0](LICENSE), as required by PyMuPDF, which reads the PDFs.
