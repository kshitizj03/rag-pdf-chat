# v2 design

Status: draft for approval, 2026-12-22. Numbers marked *target* are not measured yet.

## Intent

Ask questions across company filings (or your own PDFs) and get answers where every claim links to the
highlighted passage it came from, with published accuracy numbers.

This is a portfolio project for both software engineering and AI engineering roles. It should show two things
the author's other projects don't: slow, failure-prone background work done reliably, and search quality that
is measured instead of claimed.

A reviewer should be able to open the live site, click a sample question, click a citation, and see the
sentence highlighted on the page of the filing, all without uploading anything or signing up.

### Goals

1. Citations that can be checked: exact page, exact words, highlighted. Unsupported claims are visibly marked.
2. Search quality measured step by step on a public benchmark, including steps that turn out not to help.
3. Uploads that survive a crashed worker, with no lost or duplicated passages, proven by a test.
4. A live public demo that costs cents in normal use and has a hard ceiling if someone abuses it.
5. A stranger can run it with `docker compose up` and one API key.

### Non-goals

Accounts and login, OCR for scanned PDFs, formats other than PDF, agents or tool use, model fine-tuning,
saved chat history, teams and sharing.

### Anti-goals (it fails if any of these is true)

- The README claims something the code doesn't do. That was v1's main problem.
- It needs so many services that it never gets deployed.
- A benchmark number can't be reproduced from the repo.

## What is wrong with v1

Checked on 2026-12-22 by running the v1 backend in Docker, with a fake model where one was needed.

| Area | Finding |
|---|---|
| Model | The default model, `gemini-3.1-flash-lite-preview`, is listed by Google as shut down since 2026-05-25. The Python SDK is no longer supported either |
| Page citations | A chunk is credited to the page it starts on, but chunks run across pages. In a synthetic test at 600 tokens per page, 42% of the text was cited to the wrong page |
| Sources | Always the top 5 search results, whether or not the answer used them |
| Rate limiting | Configured, never applied: 60 of 60 rapid requests passed a limit of 30 per minute |
| Concurrency | Model calls block the server: four simultaneous 3-second answers took 12 seconds |
| Errors | A failed model call is shown to the user as if it were the answer, internal details included |
| Sessions | The browser picks its own session ID, and documents are never deleted |
| Proof | No tests, CI, benchmark or deployment |

v1 stays available at tag `v1.0.0` and branch `v1`.

## Approaches considered

| | Trade-off |
|---|---|
| **One Postgres for vectors, keyword search and the job queue (chosen)** | One thing to run, back up and reason about. Passages, their vectors and job state change in one transaction. It would need splitting up at a much larger scale |
| Redis + Celery for jobs, Qdrant for vectors, Postgres for the rest | More familiar at large scale, but four or more services, no shared transaction, and hard to host for free |
| Keep ChromaDB and fix v1 | Fastest, but no keyword search in the same query and no real job queue |

## How it works

```
Browser ──► FastAPI (serves the React app and the API)
               │  upload: store PDF, status = queued
               │  question: search ─► model ─► check citations ─► stream
               ▼
            Postgres (pgvector + full-text search + job state)
               ▲
            Worker: claim ─► read pages ─► split ─► embed ─► save, page by page
```

One Docker image with two commands, `api` and `worker`. Compose runs them separately. A small host can run
both in one container.

### Technology

| Part | Choice | Why |
|---|---|---|
| API and worker | Python 3.12, FastAPI, psycopg 3 (async pool), plain SQL, numbered `.sql` migrations | Same language as v1. The SQL is the interesting part, so no ORM |
| Database | Postgres with pgvector | See above |
| Embeddings | `bge-small-en-v1.5` (384 dimensions) run locally through `fastembed` | No quota, no cost, and anyone can reproduce the benchmark |
| Reranker | `ms-marco-MiniLM-L-6-v2`, also through `fastembed` | Apache-2.0, 80 MB, no new dependency |
| Answer model | Any OpenAI-compatible endpoint. Default: Gemini `gemini-3.5-flash-lite` | The base URL, key and model name are settings, so the next model shutdown is a config change |
| PDF | PyMuPDF (already used) | Reads text, renders pages and finds the box around a quote. It is AGPL-3.0, so this repo stays public and uses AGPL-3.0 as its licence |
| Frontend | React, Vite, Tailwind (already used) | Rewritten where citations need it |

### Data

| Table | Holds |
|---|---|
| `visitors` | id, SHA-256 of the visitor's token, last seen |
| `documents` | owner (`NULL` = shared demo filing), filename, size, page count, `status` (queued, processing, ready, failed), pages done, attempts, lease token, lease expiry, error, delete-after time |
| `document_files` | the PDF bytes |
| `passages` | document, page number, position on the page, header, text, 384-dim vector, full-text index column. Unique on (document, page, position) |
| `usage_events` | visitor, salted IP hash, kind (upload, question or model call), time. Used for limits, deleted after a day |

There is **no approximate vector index at first**. Each search is filtered to a few documents, and an exact scan
is both fast and exact at that size. The benchmark database will show at what size this stops being true, and that
measurement goes in this document. PDFs live in Postgres because the demo caps total uploads. Object storage is the
upgrade if that cap has to grow.

### Processing an upload

1. The API checks the file (PDF signature, 20 MB, visitor's limits), stores it with `status = queued` and returns
   at once.
2. A worker claims one document with `FOR UPDATE SKIP LOCKED`, sets a random lease token and a 60-second lease,
   and renews the lease while it works.
3. It reads the text, splits it and embeds it, one batch of pages at a time. Each batch is saved in one
   transaction together with `pages done`.
4. If the worker dies, the lease runs out and another worker continues from `pages done`.
5. Every write checks the lease token, so a worker that was only slow cannot write after losing its claim.
6. After 3 failed attempts the document is marked failed with a readable reason. Password-protected files, files
   over 300 pages and files with no text fail straight away, without retries.

The browser polls the document's status every 2 seconds and shows pages done.

### Splitting text into passages

A passage never crosses a page, so its page number is always right. Within a page, text is split at paragraph
and line breaks up to about 400 tokens, counted with the embedding model's own tokenizer (its limit is 512).
Text is extracted in reading order so that table rows stay on one line. Each passage also gets a short header (file name, page, nearest
heading) that is searched and embedded with it but never quoted.

### Search

1. Vector search: top 30 passages by cosine distance.
2. Keyword search: top 30 by Postgres full-text rank. Terms are joined with OR, because Postgres's default for a
   typed question is AND, which matches almost nothing. This ranking is not BM25: it doesn't account for how rare
   a word is.
3. Merge both lists by reciprocal rank fusion.
4. Rerank the top 20 and give the model the top 10.

Every search is limited to documents that are ready and are either shared or owned by this visitor, and optionally to
the documents picked in the sidebar. This rule lives in one function that all document and passage reads go through.

For a follow-up question ("and the year before?"), one short model call first rewrites it into a standalone
question using the last few messages. First questions skip this call.

**A step stays on by default only if the benchmark shows it helps** (exact rule under [Benchmark](#benchmark)) **and
search stays under 1 second** (median, one user, a container limited to 1 CPU and 2 GB). Steps that fail either test are
switched off and reported anyway.

### Answers and citations

The model gets the numbered passages and must follow each claim with a marker: the passage number and a short
quote. As in ordinary writing, `...` joins pieces of a quote. This is what makes table rows citable, because it can skip
the columns in between:

`Capex was $1,577 million in 2018 [2 "Purchases of property, plant and equipment ... (1,577)"].`

A calculated figure carries its sum, using only numbers it has quoted: `[= 1,577 / 32,765]`.

While streaming, the server holds back each marker until it is complete, then checks it:

| Check | Result shown |
|---|---|
| Every piece of the quote is in that passage, word for word and in order, with at most one line of text skipped between pieces. Spacing and typographic differences are ignored, and a number must match a whole number | A numbered citation. Clicking it opens the page with each piece highlighted |
| A piece is missing | The claim is marked "quote not found" |
| The sum uses only quoted numbers, and the server gets the same result | Marked "calculated", with the sum shown |
| A number is in none of the quotes, the question or the passage headers, even after allowing for units ("$8.7 billion" for 8,709 in millions), and isn't a checked sum | Marked "number not in the source" |
| A factual sentence has no marker | Marked "no source" |

If the documents don't contain the answer, the reply says so and shows no citations.

What this proves is that the quoted words are really in the document. It does not prove that the quote supports the
claim: reading the wrong year's column would pass, for example. So the benchmark measures that separately, and the site
says so.

The page view is an image rendered on demand, with highlight boxes drawn on top. If the words can't be located on the
image, the page opens with the quote shown beside it.

A "How this was found" panel shows the passages searched, their rank at each step, and the time each step took.

### The screen

```
┌ Filings ──────────┬ Chat ─────────────────────────┬ Source ──────────────┐
│ ☑ 3M 2018 10-K    │ What was 3M's 2018 capex?     │ 3M 2018 10-K · p. 60 │
│ ☑ Boeing 2022 10-K│                               │ ┌──────────────────┐ │
│ ☐ my-report.pdf   │ Capex was $1,577 million. [1] │ │ ...              │ │
│   page 41 of 120  │                               │ │ ▓Purchases of PP&E│ │
│                   │ ▸ How this was found (0.9 s)  │ │ ...              │ │
│ [ Upload a PDF ]  │ [ Ask a question...         ] │ └──────────────────┘ │
└───────────────────┴───────────────────────────────┴──────────────────────┘
```

On phones, the source opens over the chat and the filings list becomes a drawer. Sample questions show on the empty
chat. Keyboard use, focus and contrast meet WCAG AA, and markings never rely on colour alone.

### API

| Method | Path | |
|---|---|---|
| `GET` | `/api/documents` | shared and own documents, with progress |
| `POST` | `/api/documents` | upload, returns `202` |
| `DELETE` | `/api/documents/{id}` | own documents only |
| `GET` | `/api/documents/{id}/pages/{n}.png` | page image, cached by the browser |
| `POST` | `/api/documents/{id}/pages/{n}/boxes` | where the pieces of a quote are on that page |
| `POST` | `/api/questions` | event stream: `token`, `citation`, `trace`, then `done` or `error` |
| `GET` | `/api/health` | checks the database, reports running hours this month |

## Safety and limits

- **Visitors:** the server issues a random 256-bit token in an `HttpOnly`, `Secure`, `SameSite=Lax` cookie and
  stores only its hash. Someone else's document returns `404`, the same as one that doesn't exist.
- **Limits, checked in Postgres** (all are settings): 20 questions and 3 uploads a day per visitor, 40 questions and 6
  uploads a day per IP, and for the whole site 200 model calls and 100 MB of uploads a day. A follow-up question counts as two
  model calls. When a site-wide limit is hit, the demo says so and offers recorded sample answers, labelled as recorded and
  shipped with the app.
- **Deletion:** an upload becomes unreachable after 24 hours, or at once when the visitor removes it. An expired file is
  erased at the next cleanup, which runs whenever the app is awake and at least once a day.
- **Notice next to the upload button:** use public documents only, since passages are sent to the model provider, and when files are deleted.
- **Untrusted PDFs:** a PDF is only ever opened in a separate process with a time limit, both when a worker reads it and
  when a page is drawn. A file that hangs or crashes the reader can't take the API down. Text in a PDF may try to instruct
  the model, so the model has no tools, and its output is rendered without raw HTML, images or links.
- **Errors:** the visitor sees a plain message and a request ID. Details go only to the log.

## Benchmark

**Data.** The open [FinanceBench](https://huggingface.co/datasets/PatronusAI/financebench) set: 150 questions over 84
filings from 32 companies, each with an answer and the page that proves it (35 questions need more than one page).
The licence is CC BY-NC 4.0. A script fetches the questions and the 84 PDFs (165 MB); neither is committed. Results are published by
question ID, with attribution.

**Rules, fixed before the first run**
- Questions are split by company into about 50 for tuning and about 100 for reporting. The split is committed first.
- All 84 filings are searched together, which is harder than telling the system which filing to read.
- Before any run, a check confirms that the benchmark's page numbers line up with ours, by finding its evidence text on our
  pages.
- **Deciding measure:** the average share of proof pages found in the top 10 passages. A step is kept if it raises this by at least 2
  points on the tuning questions.
- The reporting questions are run once, for every configuration, after the defaults are chosen. They never change the
  defaults. Results come with a paired 95% bootstrap interval, resampled by company, and the README says which gains are clear and
  which could be chance.

**Part 1: search. No model calls, so it is free and repeatable.** Also reported: the share in the top 5, how high the first
proof page ranks, and the time taken.

| Run | What it adds |
|---|---|
| A | v1-style splitting: 510-token windows with 50 overlapping, running across pages. Vector search |
| B | passages that stay on one page |
| C | B + headers |
| D | C, keyword search only |
| E | C, both searches merged |
| F | E + reranker |

A passage in run A is credited with every page it touches, which favours it. Whether the page *shown to the user* is right is a
separate measure. Run A uses the new local embedding model and its tokenizer, so it is v1's splitting, not v1 itself.

**Part 2: answers.** Three runs: A's search, the best search, and the correct pages handed over directly. The third
separates search mistakes from answer mistakes. Measures:
- **Correct, wrong or declined.** Judged by a model from a different family than the one answering. The author labels
  50 answers by hand without seeing the judge's verdict, and the agreement between the two is published.
- **Citations:** share of quotes found, share on a proof page, and, on the same 50 answers, whether the quote supports the claim.

The benchmark runs on the author's own free quota (about 500 calls a day in earlier use), so runs save after every question and can
resume the next day.

**In CI:** a small search test on PDFs made for this repo, which fails if a proof page drops out of the top 5.

## Proof for the engineering side

| Claim | Check |
|---|---|
| No lost or duplicated passages | Test: kill the worker mid-document with two workers running, then compare the passages with a clean run |
| A slow worker can't overwrite | Test: let its lease expire, let another worker finish, then let the first one try to write |
| Visitors can't see each other's documents | Test: every document and question route with a second visitor's cookie |
| Limits work | Test: request number limit + 1 is refused, including when requests arrive together |
| Many users at once | Load script with a fake 3-second model at 1, 10 and 50 users: time to first word and total time, v1 against v2. Both run in a container limited to 1 CPU and 2 GB, like the live host. *Target: 10 simultaneous answers in under 10 seconds, where v1 took 12 seconds for 4* |
| The demo works | After each deploy and once a day: ask one question on the live site and require a checked citation |

Tests run against a real Postgres, with a fake model server. CI runs linting, tests and the build on every push.

## Hosting

- **Database:** Neon's free plan (1 GB, pgvector included, sleeps after 5 minutes idle). It allows 5 GB of outgoing data a month, so
  the demo filings' PDFs ship with the app, and an uploaded PDF is read from the database once and then kept on local disk.
- **App:** Google Cloud Run, one container running API and worker, 1 CPU and 2 GB of memory, at most one instance, scaling to
  zero, with CPU available for the container's whole life so the worker isn't paused between requests. The free allowance is
  450,000 GB-seconds a month, about 62 hours of running time. The first visit after a quiet period will be slow, and the
  page shows that it is waking up.
- **Model:** paid Gemini with prepaid credit and auto-reload off. Google's terms don't allow the free tier for apps offered to people in
  the EU, UK or Switzerland. Paid use also means prompts aren't used to improve Google's products. A question costs roughly a quarter of a
  cent, so the $5 minimum covers about 2,000. Development and the benchmark stay on the free tier.
- **Cost ceiling:** when the credit runs out, Gemini stops and the demo falls back to recorded answers. The daily check reads the running
  hours and switches the app off for the month above 100 hours, which caps Cloud Run at about $5. Without that switch, someone
  keeping the app awake all month would cost about $52.
- **Ruled out:** Render's free plan (512 MB and a tenth of a CPU is too small for local models) and Hugging Face
  Docker Spaces (now needs a paid plan).

Nothing except the deploy step depends on the host, so this can change late.

The demo ships with 5 filings from the benchmark's list, already processed, and sample questions written for this project.

## Order of work

Each step ends with something that works and is merged. The live link comes third so that it exists early.

1. **Foundation:** tag v1, new database, upload, worker, crash tests, CI.
2. **Ask and cite:** passages, merged search, checked citations, page highlights, the new screen.
3. **Launch:** limits, load test, deployment, daily check. The project can be shown from here on.
4. **Search benchmark:** part 1, the reranker, and final defaults.
5. **Answer benchmark:** part 2, then a README with final numbers.

## Left to the builder

Module layout, exact prompts, visual style, the fake model server, the judge model, lease and batch sizes,
and which 5 filings to ship.
Any of these can change without asking.
