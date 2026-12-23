# Ask and Cite

Ask a question about a PDF and get an answer whose quotes are checked against the document. Click a source and the page
opens with the quoted words highlighted.

**Try it: [ask-and-cite.kshitizj.workers.dev](https://ask-and-cite.kshitizj.workers.dev)**

[![A question about Nike's staff, its answer with a source, and next to it page 8 of Nike's annual report with the quoted words highlighted](docs/screenshot.png)](https://ask-and-cite.kshitizj.workers.dev)

It works with any PDF that has text, up to 300 pages and 20 MB (10 MB on the live site). Scanned pages are not supported. Five
annual reports are there to try it without an upload. The live server sleeps when nobody visits and takes about half a minute to
wake. Three sample questions have recorded answers that open at once, even then.

**Status:** live since 2026-12-23, on free plans only. An accuracy benchmark comes next. The design and the measurements so far
are in [docs/DESIGN.md](docs/DESIGN.md).

## What is checked, and what isn't

The model must follow every claim with a short quote. The server checks each one while the answer is still streaming:

| Check | If it fails, the screen says |
|---|---|
| The quote is in the passage, word for word | "quote not found" |
| Every number is in a quote, in the question or in a checked sum | "1,234: not in a quote" |
| Every factual sentence has a source | "no source" |

A calculated figure shows its sum, and the server does the sum again, with its units and sign. Numbers in a file name or
heading count as known, and so does a year or date in the cited passage.

**A found quote doesn't prove the claim.** In the first test on annual reports, one answer gave the fourth quarter's margin as
the whole year's, with a real quote. The highlighted page lets you catch that. If the app can't tell where a quote stands on the
page, it says so and highlights nothing.

## Run it

You need Docker and one free API token. Uploading works without it, answers don't.

1. Get the code:

   ```bash
   git clone https://github.com/kshitizj03/rag-pdf-chat
   cd rag-pdf-chat
   cp .env.example .env
   ```

2. Fill in `.env`: the account ID of a free [Cloudflare](https://dash.cloudflare.com) account and an
   API token with the "Workers AI" permission. Or set `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` and `LLM_EXTRA_BODY={}` for
   another OpenAI-compatible API.
3. Start it, then open http://localhost:3000 and upload a PDF:

   ```bash
   docker compose up --build -d
   ```

The first upload also downloads the embedding model, which runs on your machine. Only the answer model is remote: it gets
your question, the ten passages found for it and, for a follow-up, the last few messages.

To add example reports, which all visitors share and which never expire, put PDFs in `filings/` and run
`docker compose run --rm --build -v "./filings://filings:ro" api sh -c "python -m app.demo /filings/*.pdf"`.

`docker compose down` stops everything and keeps your documents, `docker compose down -v` deletes them too.

## A worker can die halfway through

Another one then carries on from the last saved batch of pages. Tried on 3M's 2018 annual report (160 pages): one worker was
killed after 60 pages, the other took over when the 60-second lease ran out, and the document was ready 117 s after the upload.
All 391 passages were identical to those from a fresh read of the PDF.

This test kills real worker processes and compares the result with an undisturbed run:

```bash
docker compose run --rm --build test tests/test_crash.py -v
```

## How it is built

```
React  ->  FastAPI: search -> model -> check quotes -> stream
              |
           Postgres (pgvector): PDFs, job state, passages, vectors
              |
           Worker: claim -> read 10 pages -> split -> embed -> save -> next 10
```

- **One Postgres** holds the vectors, the keyword index and the job queue.
- **Queue:** a worker claims a document with `FOR UPDATE SKIP LOCKED` and renews a lease on it. Each batch is saved in one
  transaction with its progress, and every write checks the lease.
- **Search:** vector search and keyword search, merged by reciprocal rank fusion. A passage never crosses a page.
- **PDFs** are only opened in a child process with a time limit and a memory limit. Nothing from their text is logged.
- **Visitors** have no accounts. A random token keeps their documents apart, and uploads expire after 24 hours. The browser keeps
  that token, and page images for up to a day. The conversation is gone when you close the page.
- Python 3.12, FastAPI, psycopg 3 and plain SQL. React, TypeScript and Tailwind.

The tests need no API key:

```bash
docker compose run --rm --build test
```

## Deploy your own

Three free plans, no payment card. They stop at their limit instead of charging:

| Service | What it does | Free limit that matters |
|---|---|---|
| [Neon](https://neon.com) | Postgres | 1 GB stored, 5 GB sent and 100 compute-hours a month |
| [Render](https://render.com) | API and worker | 5 GB sent a month, sleeps after 15 idle minutes |
| [Cloudflare](https://dash.cloudflare.com) | Site and models | 10,000 "neurons" a day, about 200 questions |

1. **Neon:** create a database, fix its compute size at 0.25 and copy the direct connection string.
2. **Render:** create a free Docker web service with the root directory `backend`, the command `./start.sh`, no health check path, and:

   ```
   DATABASE_URL=<from Neon>            IP_SALT=<a long random text>
   CLOUDFLARE_ACCOUNT_ID=<yours>       CLOUDFLARE_API_TOKEN=<yours>
   CLIENT_IP_HEADER=cf-connecting-ip   EMBED_BACKEND=cloudflare
   MAX_UPLOAD_MB=10                    IDLE_POLL_SECONDS=600
   UPLOADS_PER_DAY=5                   UPLOADS_PER_IP=3
   SITE_ORIGIN=https://ask-and-cite.<your subdomain>.workers.dev
   ```

3. **Cloudflare:** in `frontend/`, run `npm ci` and `npx wrangler login`. Set `VITE_API_URL` to Render's address, `VITE_SITE_URL` to the one
   in `SITE_ORIGIN` and `VITE_MAX_UPLOAD_MB` to `10`, then run `npm run deploy`.

After a change of `backend/`, start a deploy in Render by hand if it doesn't start one itself.

[docs/DESIGN.md](docs/DESIGN.md#hosting) says what each setting is for, how to add the reports and how to check the site.

The earlier version is on the [`v1`](https://github.com/kshitizj03/rag-pdf-chat/tree/v1) branch.

## Licence

[AGPL-3.0](LICENSE), as required by PyMuPDF, which reads the PDFs.
