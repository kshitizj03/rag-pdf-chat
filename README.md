# Ask your filings (v2, in progress)

The goal: ask questions across company filings or your own PDFs, and get answers where every claim links to the
highlighted passage it came from.

**You can't ask questions yet.** v2 is a rebuild, and only the part underneath exists: getting a PDF safely into the
database. The plan is in [docs/DESIGN.md](docs/DESIGN.md).

## What works today

- An API for anonymous visitors to upload, list and delete PDFs, with daily limits (switched off in Docker Compose).
  Other visitors can't see your uploads, and they expire after 24 hours.
- A job queue in Postgres and a worker that reads each PDF, splits it into passages that never cross a page, and stores
  them with their embeddings, showing progress after every 10 pages.
- PDFs are only opened in a child process with a time limit and a memory limit, and nothing from their text is logged.

## A worker can die halfway through

Kill a worker in the middle of a PDF and another one carries on from the last saved batch of pages.

Tried on 3M's 2018 annual report (160 pages) with two workers: the upload returned in 0.1 s, the working one was
killed with `SIGKILL` after 60 pages, the other took over when the 60-second lease ran out, and the document was ready
117 s after the upload. All 391 passages were identical to those from a fresh read of the PDF.

To run it yourself, this kills real worker processes and compares the result with an undisturbed run:

```bash
docker compose run --rm --build test tests/test_crash.py -v
```

Or by hand: start the app as below, upload a PDF of a hundred pages or more, and once `pages_done` is above 0:

```bash
docker compose kill worker
docker compose up -d worker
```

`pages_done` stays where it was until the dead worker's lease runs out (up to 60 s), then continues from there.

## Run it

You need Docker. Uploads need no API key: embeddings are computed on your machine, and the first upload downloads the model.

```bash
git clone -b v2 https://github.com/kshitizj03/rag-pdf-chat
cd rag-pdf-chat
docker compose up --build -d
```

Then, once `curl http://localhost:8000/api/health` answers, upload a PDF of your own:

```bash
TOKEN=$(curl -s -X POST http://localhost:8000/api/visitors | cut -d'"' -f4)
curl -s -H "Authorization: Bearer $TOKEN" -F file=@report.pdf http://localhost:8000/api/documents
curl -s -H "Authorization: Bearer $TOKEN" http://localhost:8000/api/documents   # status and pages_done
```

Questions also need a model that writes the answers. Copy `.env.example` to `.env`, fill in the account id and an API
token of a free Cloudflare account (or `LLM_BASE_URL`, `LLM_API_KEY` and `LLM_MODEL` for another OpenAI-compatible API), and
run `docker compose up -d` again.

## How it is built

```
curl ──► FastAPI ──► Postgres (pgvector): PDF, job state, passages, vectors
                          ▲
             Worker: claim ─► read 10 pages ─► split ─► embed ─► save ─► next 10
                        └── PDF child process
```

- A worker claims a document with `FOR UPDATE SKIP LOCKED` and holds it under a lease that it keeps renewing.
- Each batch of passages is saved in one transaction with the progress it stands for, and every write checks the lease,
  so a worker that was only slow can't write after losing its claim.
- Python 3.12, FastAPI, psycopg 3 and plain SQL. The embedding model is `bge-small-en-v1.5`, run locally or on
  Cloudflare Workers AI ([.env.example](.env.example)).

Tests run against a real Postgres with no API keys: `docker compose run --rm --build test`.

## The rest of the repo

- `frontend/` is still v1's screen and does not work with the v2 API.
- v1, the earlier chat-with-a-PDF app, is on the [`v1`](https://github.com/kshitizj03/rag-pdf-chat/tree/v1) branch
  (tag `v1.0.0`).

## Licence

[AGPL-3.0](LICENSE), as required by PyMuPDF, which reads the PDFs.
