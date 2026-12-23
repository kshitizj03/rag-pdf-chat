# Ask and Cite: design

Status: approved 2026-12-22. Steps 0 to 2 of the [order of work](#order-of-work) are built. Step 3, the launch, is built and was
tried on one machine, but nothing is live yet. The rest is a plan. Numbers marked *target* are not measured yet.

## Intent

Ask questions about your PDFs and get answers where every claim links to the highlighted passage it came from, with
published accuracy numbers. Any PDF with text works. Company filings are the main example and the benchmark, because
their answers are figures in long documents that anyone can look up.

This is a portfolio project for both software engineering and AI engineering roles. It should show two things
the author's other projects don't: slow, failure-prone background work done reliably, and search quality that
is measured instead of claimed.

A reviewer should be able to open the live site, click a sample question, click a citation, and see the
sentence highlighted on the page of the filing, all without uploading anything or signing up.

### Goals

1. Citations that can be checked: exact page, exact words, highlighted. Unsupported claims are visibly marked.
2. Search quality measured step by step on a public benchmark, including steps that turn out not to help.
3. Uploads that survive a crashed worker, with no lost or duplicated passages, proven by a test.
4. A live public demo that costs nothing and needs no payment card. When a free limit is reached it stops; it never bills.
5. A stranger can run it with `docker compose up` and one API key.

### Non-goals

Accounts and login, OCR for scanned PDFs, formats other than PDF, agents or tool use, model fine-tuning,
saved chat history, teams and sharing.

### Anti-goals (it fails if any of these is true)

- The README claims something the code doesn't do. That was v1's main problem.
- It needs so many services that it never gets deployed.
- It uses any service that needs a card or can charge money.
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
Browser ──► FastAPI                  (the React app is served separately, as static files)
               │  upload: store PDF, status = queued
               │  question: search ─► model ─► check citations ─► stream
               ▼
            Postgres (pgvector + full-text search + job state)
               ▲
            Worker: claim ─► read pages ─► split ─► embed ─► save, page by page
```

The API and the worker are separate processes from one Docker image. Compose runs them as two services, and the worker can be scaled.
For the live site, `start.sh` runs both in one small container.

### Technology

| Part | Choice | Why |
|---|---|---|
| API and worker | Python 3.12, FastAPI, psycopg 3 (async pool), plain SQL, numbered `.sql` migrations | Same language as v1. The SQL is the interesting part, so no ORM |
| Database | Postgres with pgvector | See above |
| Embeddings | `bge-small-en-v1.5` (384 dimensions) | Small, open (MIT), and available both as a download and on Cloudflare's free allowance |
| Reranker | `bge-reranker-base` | Same reasons |
| Where those two run | On the machine itself (`fastembed`) for local use, tests and the benchmark. On Cloudflare Workers AI for the live site | The benchmark needs no key or quota, and the live app stays small enough for free hosting. A test compares both on the same passages, and no benchmark number is published unless they match |
| Answer model | Any OpenAI-compatible endpoint. Default: `gemma-4-26b-a4b-it` on Cloudflare Workers AI, without hidden reasoning ([trial](#the-answer-model)) | The base URL, key and model name are settings, so the next model shutdown is a config change |
| PDF | PyMuPDF (already used) | Reads text, renders pages and finds the box around a quote. It is AGPL-3.0, so this repo stays public and uses AGPL-3.0 as its licence |
| Frontend | React, TypeScript, Vite, Tailwind | Rewritten from v1's. The types describe the events of the answer stream |

### Data

| Table | Holds |
|---|---|
| `visitors` | id, SHA-256 of the visitor's token, last seen |
| `documents` | owner (`NULL` = shared demo filing), filename, size, page count, `status` (queued, processing, ready, failed), pages done, attempts, lease token, lease expiry, error, delete-after time |
| `document_files` | the PDF bytes |
| `passages` | document, page number, position on the page, header, text, 384-dim vector, full-text index column. Unique on (document, page, position) |
| `usage_events` | visitor, salted IP hash, kind (new visitor, upload, question, model call or page image), time. Used for limits, deleted after a day |

There is **no approximate vector index at first**. Each search is filtered to a few documents, and an exact scan
is both fast and exact at that size. The benchmark database will show at what size this stops being true, and that
measurement goes in this document. PDFs live in Postgres because the demo caps total uploads. Object storage is the
upgrade if that cap has to grow.

### Processing an upload

1. The API checks the file (PDF signature, size, visitor's limits), stores it with `status = queued` and returns
   at once. The size limit is a setting: 20 MB locally, 10 MB for the live site.
2. A worker claims one document with `FOR UPDATE SKIP LOCKED`, sets a random lease token and a 60-second lease,
   and renews the lease while it works.
3. It reads the text, splits it and embeds it, one batch of pages at a time. Each batch is saved in one
   transaction together with `pages done`.
4. If the worker dies, the lease runs out and another worker continues from `pages done`.
5. Every write checks the lease token, so a worker that was only slow cannot write after losing its claim.
6. After 3 failed attempts the document is marked failed with a readable reason. Password-protected files, files
   over 300 pages and files with no text fail straight away, without retries. So do files with more than 1,000
   passages, or more than 300,000 characters in one batch of 10 pages ("This PDF has too much text.").
7. If the model provider refuses or can't be reached, the document waits a minute and keeps its attempts. The worker then
   claims nothing until a one-word test call succeeds, tried every minute, because each claim downloads the whole file
   from the database. If the test call succeeds but documents are still refused, the wait doubles each time, up to 15 minutes,
   until a batch gets through.

The browser polls the document's status every 2 seconds and shows pages done.

**An idle worker lets the database sleep.** It asks for work every 2 seconds until 90 seconds after it started, was woken or last
held a document. That is longer than a lease, so after a restart it finds its own unfinished document. It also keeps asking while
another worker still has one, and after a database error. Then it asks only every `IDLE_POLL_SECONDS`: 2 by default, 600 for the live
site. An upload wakes it by touching a file in the temporary folder, which it looks at once a second. That only works where the API and
the worker share that folder, so Compose keeps the 2 seconds.

The live host stops the container after 15 idle minutes and gives no warning. That is just another crashed worker: when the site wakes,
the lease has run out and the worker continues from `pages done`.

**Tried on 3M's 2018 annual report** (160 pages): one worker was killed after 60 pages, the other took over when the 60-second lease ran
out, and the document was ready 117 s after the upload. All its passages were identical to those from a fresh read of the PDF. The test
`docker compose run --rm --build test tests/test_crash.py -v` kills real worker processes in the same way.

### Splitting text into passages

A passage never crosses a page, so its page number is always right. Within a page, text is split at paragraph
and line breaks up to about 400 tokens, counted with the embedding model's own tokenizer (its limit is 512). A
twelfth of the characters, without blanks, counts instead if that is more, and a gap keeps at most 250 blanks. A long unknown word is
one token and a blank none, so a PDF made of them gave passages of 29,000 characters and more, and checking an answer about it held up
all other visitors for over a second.
Text is extracted in reading order so that table rows stay on one line. Each passage also gets a short header (file name, page, nearest
heading) that is searched and embedded with it but never quoted.

### Search

1. Vector search: top 30 passages by cosine distance.
2. Keyword search: top 30 by Postgres full-text rank. Terms are joined with OR, because Postgres's default for a
   typed question is AND, which matches almost nothing. This ranking is not BM25: it doesn't account for how rare
   a word is.
3. Merge both lists by reciprocal rank fusion and give the model the top 10.
4. *Not built yet:* rerank the top 20 before taking the 10. The benchmark decides whether it stays.

Every search is limited to documents that are ready and are either shared or owned by this visitor, and optionally to
the documents ticked on the screen. This rule lives in one function that all document and passage reads go through.

For a follow-up question ("and the year before?"), one short model call first rewrites it into a standalone
question using the last few messages. First questions skip this call. If it fails, the question is searched as it was typed.
The browser keeps the conversation and sends those messages along. The server stores none of it.

**A step stays on by default only if the benchmark shows it helps** (exact rule under [Benchmark](#benchmark)) **and
search stays under 1.5 seconds** (median, one user, on the live site). Steps that fail either test are switched off and
reported anyway.

### Answers and citations

The model gets the numbered passages and must follow each claim with a marker: the passage number and a short
quote. As in ordinary writing, `...` joins pieces of a quote. This is what makes table rows citable, because it can skip
the columns in between:

`Capex was $1,577 million in 2018 [2 "Purchases of property, plant and equipment ... (1,577)"].`

A calculated figure carries its sum, using only numbers it has quoted: `[= 1,577 / 32,765]`.

While streaming, the server holds back each marker until it is complete, then checks it:

| Check | Result shown |
|---|---|
| Every piece of the quote is in that passage, word for word and in order, with at most one line of text skipped between pieces. The amount of spacing and typographic differences are ignored, but words and numbers must be separated in the same places. A word broken at the end of a line is recognised, and a quote can't start or end inside a word, a number or a negation such as "can't" | A numbered citation. Clicking it opens the page with each piece highlighted |
| A piece is missing | The claim is marked "quote not found" |
| The sum uses at least two quoted numbers with the same unit, and the server gets the same result, sign included. Results of earlier checked sums and the constants 1, 2, 100 and 365 are allowed too | Marked "calculated", with the sum shown, and its result if that is negative |
| A number is in none of the quotes so far, the visitor's questions or the passage headers, even after allowing for units ("$8.7 billion" for 8,709 in millions), and isn't a checked sum. A year or a date may also come from the text of a cited passage. Where a passage states its unit ("in millions"), only that unit counts. "5 people" doesn't support $5 billion, and 22% doesn't support 22 employees | Marked "not in a quote", with the number |
| A factual sentence has no marker | Marked "no source" |

If the documents don't contain the answer, the reply says so and shows no citations.

What this proves is that the quoted words are really in the document. It does not prove that the quote supports the
claim: reading the wrong year's column would pass, for example. This does happen: in the [first real run](#first-run-with-the-real-model)
one answer gave the fourth quarter's margin for the whole year, with a real quote. So the benchmark measures that separately,
and the screen says so under every answer.

These checks were tightened after a review found false quotes and sums that passed, such as
"We are nowhere" for "We are now here" or 3 - 8 = 5. Its examples are tests now. Known gaps remain: a quoted "Note 5" still supports
"$5 billion", for example, and a stricter rule can mark an unusual but correct sentence.

The page view is an image rendered on demand, with highlight boxes drawn on top. A quote is highlighted in the passage it was checked
against, also when the same words stand elsewhere on the page. Within the passage, the pieces that stand closest together win, so that a
figure is highlighted with the label of its own row. If the passage's text doesn't stand exactly once on the page, for example because
the words of a row come in another order, nothing is highlighted and the page opens with the quote shown beside it. That was so for 2 of
1,190 passages in three reports and a paper.

A "How this was found" panel shows the passages searched, their rank at each step, and the time each step took.

### The screen

```
┌ Ask and Cite ──── [New chat] [Documents] ┬ Page 60, 3M annual report 2018 ─┐
│ What was 3M's 2018 capex?                │ "Purchases of PP&E ... 1,577"   │
│                                          │ ┌─────────────────────────────┐ │
│ Capex was $1,577 million. [1]            │ │ ...                         │ │
│                                          │ │ ▓Purchases of PP&E    1,577▓│ │
│ ▸ How this was found (0.9 s)             │ │ ...                         │ │
│                                          │ │                             │ │
│ [ Ask a question                  Ask ]  │ └─────────────────────────────┘ │
└──────────────────────────────────────────┴─────────────────────────────────┘
```

One thing at a time: ask, read the answer, see its page. On a wide screen the first source of a finished answer opens by itself. Two
columns need about 1100 px. Below that the source opens over the chat. Yellow means words from the document that were checked. Only the
headline and dark mode's main button use it for something else.

**The document list** is a drawer behind the "Documents" button. It keeps a visitor's own documents apart from the example reports,
which everybody sees. Whoever uploads a document asks about that one: the example reports are unticked then, and can be ticked again.

**The start screen** comes before the first question or upload, and "New chat" leads back to it: a question box, three sample questions
and the upload. A sample question opens a recorded answer at once, without the API: the server's own events, page images and highlight
boxes, saved by `scripts/record_samples.py`. It refuses to save an answer that lacks the expected words, has a quote that wasn't found,
or is marked. A recorded answer always says "Recorded answer", and names its date and model under "How this was found". "Ask it live"
asks the same question of the server, in the example reports.

Keyboard use, focus and contrast aim to meet WCAG AA, and markings never rely on colour alone.

### API

| Method | Path | |
|---|---|---|
| `POST` | `/api/visitors` | returns a new visitor token |
| `GET` | `/api/documents` | shared and own documents, with progress |
| `POST` | `/api/documents` | upload, returns `202` |
| `DELETE` | `/api/documents/{id}` | own documents only |
| `GET` | `/api/documents/{id}/pages/{n}.png` | page image, cached by the browser |
| `POST` | `/api/documents/{id}/pages/{n}/boxes` | where the pieces of a quote are on that page, given the passage they were checked in |
| `POST` | `/api/questions` | question, earlier messages and picked documents in, event stream out (below) |
| `GET` | `/api/health` | checks the database, `503` if it doesn't answer within 4 seconds |

The events of an answer, `trace` first and `done` or `error` last:

| Event | Holds |
|---|---|
| `trace` | the question as it was searched, the passages found with their rank in both searches, time per step |
| `token` | a piece of the answer's text |
| `citation` | number, document, page, passage, the pieces of the quote, and whether they were found |
| `sum` | a checked calculation |
| `sentence` | the sentence just sent is complete: whether it lacks a source, and which of its numbers do |
| `done` or `error` | whether the question was declined, with times, or a plain message with a request ID |

The model has 90 seconds for an answer, and the whole stream 120. After that it ends with an `error` event. So does an answer that the
model's length limit cuts off: the text so far stays, and the message says that it was cut. Only finished answers are sent along to
explain a follow-up question.

## Safety and limits

- **Visitors:** the server issues a random 256-bit token and stores only its hash. The browser keeps it in local storage and sends it as a
  bearer token. A cookie would not work reliably, because the site and the API are on different domains. The API only accepts browser
  requests from the site's own address, and a strict content security policy guards the stored token. Tabs opened at the same time share one
  visitor. Other sites can't show this one in a frame. Someone else's document returns `404`, the same as one that doesn't exist.
- **Limits, checked in Postgres** (all are settings, and Compose switches them off):

  | A day | Per visitor | Per IP | Whole site |
  |---|---|---|---|
  | Questions | 20 | 40 | no limit of its own |
  | Model calls (a follow-up question takes two) | | | 100 |
  | Uploads | 2 | 4, live 3 | 10, live 5 |
  | Page images | 100 | 120 | 250 |
  | New visitors | | 50 | none, because a single person could use it up and lock everyone out |

  IPv6 addresses count by their /48, because one client can hold a whole one. A page image is counted before it is drawn, so a refused
  request costs no work. One that the browser has kept isn't counted, and neither are highlight boxes. When a question is refused, by a
  limit or by the model provider, the screen says so. The recorded sample answers still work.
- **Half-sent uploads:** the first megabyte of an upload stays in memory. So an upload has 120 seconds to arrive, and the live
  site serves fewer than 50 connections at once and answers the others with `503`. Tested in a 512 MB container with 400
  connections that each sent 1 MB and stopped: memory rose from 95 to at most 179 MB, and the API answered normally again after
  2 minutes. Without the two limits the container was killed.
- **Half-sent questions:** a question or quote has 20 seconds to arrive, because it is read before the token is checked. Before that limit, 49
  requests that sent one byte and stopped kept the API at `503` for as long as they stayed open. This covers slow bodies only: a client that
  holds connections open in other ways can still take them all. The recorded answers don't need the API.
- **Request sizes:** a question with its history may have 256 KB, and the pieces of a quote 8 KB.
- **Pages are drawn one at a time**, and each visitor holds one place in the queue, so nobody can fill it. A slow file
  still delays the others by up to 20 seconds. A document that fails or runs over time is left alone for 30 seconds, and twice as long after each further failure, up to
  an hour.
- **Deletion:** an upload becomes unreachable after 24 hours, or at once when the visitor removes it. An expired file is
  erased by a cleanup job, which runs together with the worker's polls, at most every 10 minutes. While the live server sleeps nothing is erased, so it happens at the next start. A visitor not seen for 30 days is
  forgotten.
- **Copies:** the API keeps up to 20 PDFs on its disk for up to 6 hours, so that the database rarely sends them again. A copy goes when its
  document is deleted or expires, and each request checks first whether the visitor may see the document. The browser may keep page
  images for a day.
- **Notice next to the upload button:** use public documents only, passages are sent to Cloudflare to be processed, and when
  files are deleted. Cloudflare states that it doesn't train on or keep this content.
- **Untrusted PDFs:** a PDF is only ever opened in a separate, reusable child process with a time limit and a memory limit, both when a worker reads it
  and when a page is drawn. If it runs over time, handing over the result included, the child is killed and a new one started. A file
  that hangs or crashes the reader can't take the API down. The memory limit is 192 MB, and the six filings tried under 20 MB need at most
  117. In a 512 MB container, PDFs made to fill that limit were processed and viewed at the same time, 20 times: memory reached 397 MB, and
  nothing was killed. Text in a PDF may try to instruct the model, so the model has no tools, and its output is rendered without raw HTML,
  images or links.
- **Errors:** the visitor sees a plain message and a request ID. Details go only to the log.
- **Logs:** nothing from a visitor's PDF reaches them, neither its text nor its file name. The worker logs an unexpected
  error as its type and place only, because a database error message can quote a row.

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
separate measure. Run A uses the new embedding model and its tokenizer, so it is v1's splitting, not v1 itself.

**Part 2: answers.** Three runs: A's search, the best search, and the correct pages handed over directly. The third
separates search mistakes from answer mistakes. Measures:
- **Correct, wrong or declined.** Judged by a model from a different family than the one answering. The author labels
  50 answers by hand without seeing the judge's verdict, and the agreement between the two is published.
- **Citations:** share of quotes found, share on a proof page, and, on the same 50 answers, whether the quote supports the claim.

The answering model is the one the live site uses, so the published numbers describe the demo. It is picked by a small trial of the free
models on the tuning questions, larger than the [first one](#the-answer-model). Runs stay inside the daily free allowance, so they save after every question and resume the next
day.

**In CI:** a small search test on PDFs made for this repo, which fails if a proof page drops out of the top 5.

## Proof for the engineering side

| Claim | Check |
|---|---|
| No lost or duplicated passages | Test: kill the worker mid-document with two workers running, then compare the passages with a clean run |
| A slow worker can't overwrite | Test: let its lease expire, let another worker finish, then let the first one try to write |
| Visitors can't see each other's documents | Test: every document and question route with a second visitor's token |
| Limits work | Test: request number limit + 1 is refused, including when requests arrive together |
| Quotes are checked and highlighted right | Tests on quotes, table rows, units and sums. 33 real answers were replayed after the checks were tightened. In the first real run, 51 highlights were compared with the page by eye |
| The demo works | After each deploy and once a day: ask one question on the live site and require a checked citation |

Tests run against a real Postgres, with a fake model server and no API keys. CI runs linting, tests and the build on every push to `main` and `v2` and on pull requests.

## Hosting

Everything is on a free plan with no payment card, and stops at its limit instead of charging. Limits were checked on
2026-12-22 and 2026-12-23. The app is live at [ask-and-cite.kshitizj.workers.dev](https://ask-and-cite.kshitizj.workers.dev) since
2026-12-23, with the API and the database in Singapore.

| Part | Service | Free limit that matters | At the limit |
|---|---|---|---|
| React app and recorded answers with their page images | Cloudflare static files (a Worker without a script) | No limit on requests, 25 MB a file | n/a |
| API and worker | Render free web service (a tenth of a CPU, 512 MB) | 750 hours a month, which is more than a full month. 5 GB of outgoing data a month, and data sent to the database and to other APIs counts. Sleeps after 15 idle minutes | All free services on the account are suspended until next month |
| Database | Neon Free, with pgvector | 1 GB stored, 5 GB of outgoing data a month, 100 compute-hours a month (400 hours at the smallest size, 0.25). Sleeps after 5 idle minutes | Full storage: new writes fail. The other two: suspended until next month |
| Models | Cloudflare Workers AI | 10,000 "neurons" a day | Requests fail until the next day, and the demo shows recorded answers |

**The free limits add up.** "Worst" means that every limit of the site is used up every day. Calculated, not measured:

| Limit | Uses | Worst case |
|---|---|---|
| Workers AI, 10,000 neurons a day, resets at 00:00 UTC, then requests fail | 100 model calls at 48 on average (70 at most), 5 uploads at 940 at most | 9,500 on average, 11,700 if every answer had full length too. Then the site falls back to recorded answers |
| Render, 5 GB out a month, then suspended | 5 uploads of 16 MB and 250 page images of 0.23 MB a day | 2.4 + 1.7 = 4.1 GB. Pages like the example reports' weigh that much. A page that is one photo can have 2 MB, so PDFs full of photos could use up the month |
| Neon, 5 GB out a month, then suspended | The worker reads each upload once. The API reads a PDF again after 6 hours or a restart | 1.5 GB for the worker. The API's share depends on use and isn't measured yet |
| Neon, 400 hours a month at the smallest size | Awake while someone uses the site, and 5 minutes after. An idle worker's poll every 10 minutes wakes it too, until the container sleeps | A visitor who keeps it awake on purpose can use this up. Accepted |
| Cloudflare static files | The site, the recorded answers and their pages | n/a |

An upload leaves Render once as a file on its way to the database, and once more as passages, vectors and the text sent to the
model: about 16 MB for the largest one allowed (10 MB, 1,000 passages).

**Two decisions changed on the way.** Uploads and questions were to share one daily model budget. Lower fixed limits do the same without new
code: 5 uploads a day instead of 10. If the allowance runs out anyway, recorded answers still work, and an upload waits and
continues later. And page images got a daily limit, because they are the other large part of what leaves Render.

**Not on Vercel, on purpose.** Vercel can pause every project on an account when one goes over its free limits, and other projects live
on that account. The Render account holds nothing else, so the worst case is that this demo goes to sleep.

**To deploy your own:**

1. Neon: create a database, fix its compute size at 0.25 and copy the direct connection string.
2. Render: create a free Docker web service with the root directory `backend` and the settings below. Later changes may need a deploy
   started by hand.
3. Cloudflare: in `frontend/`, run `npm ci` and `npx wrangler login`, set the three values below, then run `npm run deploy`.

**Settings for the live site: the API and worker on Render**

| Setting | Value |
|---|---|
| Start command | `./start.sh`, which runs the API and the worker. The image's own command runs only the API |
| `DATABASE_URL` | Neon's direct connection string, not the pooled one |
| `IP_SALT` | A random secret. With the default, the stored address hashes can be reversed |
| `CLIENT_IP_HEADER` | `cf-connecting-ip`. Without it all visitors count as one address and share its limits |
| `SITE_ORIGIN` | The address of the site, which is the only one the API accepts browser requests from. No slash at the end |
| `MAX_UPLOAD_MB` | `10` |
| `UPLOADS_PER_DAY`, `UPLOADS_PER_IP` | `5` and `3`. The other limits keep their defaults |
| `IDLE_POLL_SECONDS` | `600`, so that the database can sleep |
| `EMBED_BACKEND` | `cloudflare`, with `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN` |

`/api/health` must not be set as Render's health check, because it would keep the database awake. Neon's compute size must be
fixed at 0.25, because it can otherwise grow under load and use up its hours faster.

**The site** is built and uploaded by `npm run deploy` in `frontend/`. It needs three values and refuses to run if one is missing or an address
isn't a public `https` one:

| Value | |
|---|---|
| `VITE_API_URL` | The API's address. The page's own policy allows no connection to any other |
| `VITE_SITE_URL` | The site's address, for the picture in link previews. `https://ask-and-cite.<subdomain>.workers.dev`, where the Cloudflare account sets the subdomain |
| `VITE_MAX_UPLOAD_MB` | `10`, the same as the API's |

`frontend/public/_headers` adds what the page's own policy can't say: no other site may show it in a frame. Files under `/assets/` have a hash in their
name and are kept for a year. All others are checked with the server each time.

**The example reports** are added from another machine, with their PDFs in `filings/` and the live `DATABASE_URL` set in the shell:

```bash
docker build -t ask-and-cite backend
docker run --rm -v "./filings://filings:ro" -e DATABASE_URL ask-and-cite sh -c "python -m app.demo /filings/*.pdf"
```

On your own machine it is
`docker compose run --rm --build -v "./filings://filings:ro" api sh -c "python -m app.demo /filings/*.pdf"`.

The live worker finds them at once when the service is started again, or at its next poll, after 10 minutes at most while the service is awake. Reading them takes about 5 minutes. To replace a
report, delete its row, add the new file and restart the API, which may still hold the old one.

**The daily check.** `python scripts/smoke.py API_URL SITE_URL` waits up to 3 minutes for the API, asks one fixed question about the five reports, and requires a found
quote, its page image and its highlight. It also checks that the API accepts the site's address and that the site sends its frame header.
`.github/workflows/live.yml` runs it every day at 06:17 UTC and by hand, once the repository variables `API_URL` and `SITE_URL` are set. It
uses one model call. GitHub mails the owner when it fails, and switches the schedule off after 60 days without a commit.

**Waking up.** A small test app on Render took 12.6 seconds to answer after sleeping. The full app took 12 to 18 seconds from container start to its first answer
on a development machine limited to a tenth of a CPU, so on Render expect that on top of its own start. The site itself loads at once, because it is static, and the
sample questions work straight away with highlighted pages. Meanwhile it asks the API again and again, which wakes it. If there is no answer after
2 seconds, a line says that the server is starting. Live questions and uploads open when it is ready. After 2 minutes the line says that live questions
aren't available right now, with a "Try again" button. After that, the page asks once more whenever the visitor comes back to its tab.

**Hosting check, 2026-12-22.** A throwaway app on Render's free plan (Virginia), next to a Neon database in us-east-1:

| Checked | Result |
|---|---|
| PDF page read / drawn in the child process | 0.04 to 0.10 s / 0.11 to 0.20 s, after 5 s to start the child once |
| Memory, app and PDF child | 156 MB of 512 MB |
| Neon | First connection 0.6 s, queries 0.01 to 0.05 s, pgvector available |
| Streamed answer from Workers AI | Arrives in pieces, first one after 0.7 to 1.6 s |
| Visitor's address | `CF-Connecting-IP` is the true address, and a request that forges it is rejected. The first address in `X-Forwarded-For` can be forged, so it is never used |
| Temporary files | On disk, not in memory |

Checked from a development machine, not from Render: Workers AI and local embeddings of the same 20 passages are identical (lowest cosine similarity
1.00000), and reranking 20 passages took 0.35 to 0.48 seconds. In a container with a tenth of a CPU, reading 10 pages of real filings took 2.4 to 5.9
seconds.

**The whole app in the live shape, 2026-12-22.** The image built from `requirements.txt`, with `start.sh` running the API
and the worker (the container exits if either does), on a development machine with a tenth of a CPU and 512 MB. A
local fake stood in for Workers AI, so the real service's network time is not included.

| Measured | 3M 2018 10-K (160 pages, 1.25 MB) | Coca-Cola 2021 10-K (183 pages, 9.8 MB) |
|---|---|---|
| Upload answered | 0.4 s | 1.1 to 1.3 s |
| Ready | 57 s | 71 to 74 s |
| Peak memory, of which page cache | 232 MB, 91 MB | 271 MB, 108 MB |

Idle memory was 128 to 131 MB (about 43 MB of it page cache), and the peak with both files one after the other 277 MB.
`/api/health` answered in 0.24 s (median) and 0.37 s at most while a file was processed. At this rate a 300-page upload
takes about 2 minutes.

**The same with questions, 2026-12-23.** The same small container and stand-in models. While each report was processed, a question, a
page image and its highlight boxes were requested together, again and again:

| Measured | 3M (160 pages) | Coca-Cola (183 pages) |
|---|---|---|
| Ready | 76 s | 106 s |
| First words of an answer, without the real model's time | 0.6 to 1.6 s | 0.6 to 1.6 s |
| Page image | 1.0 to 2.2 s | 0.9 to 2.1 s |
| Peak memory, including page cache | 293 MB | 331 MB |

With nothing else going on, the first words took 0.3 to 0.4 s and a page image 0.5 to 0.6 s. The very first image after a start took 5.2 s,
because the PDF child has to start. There was one round of requests at a time. Many users at once were not measured: this is a
portfolio demo with small daily limits, not a service for a crowd.

**How far the models go.** With 10 passages in the prompt, a question cost 48 neurons in the trial below, so the 100 model calls a day need
about half of the allowance. The rest is an estimate. Preparing a 300-page upload costs about 400, and one at the limit of 1,000 passages about 940. The
site-wide limits above are set from this and will be corrected with what the live site really uses.

### The answer model

A trial on 2026-12-23: 14 questions on the two reports above, the same top 10 passages for each model, temperature 0, hidden reasoning off.

| Model on Workers AI | Right | Quotes found word for word | Neurons per question | First words / whole answer (median) |
|---|---|---|---|---|
| **gemma-4-26b-a4b-it (chosen)** | 11 of 14 | 31 of 31 | 48 | 0.7 s / 1.9 s |
| glm-4.7-flash | 12 of 14 | 27 of 28 | 28 | 0.5 s / 1.5 s |
| gpt-oss-20b | 12 of 14 | 16 of 18 | 87 | 0.7 s / 1.0 s |

Gemma was chosen because all its quotes were exact, and because it declined a question that GLM answered with a wrong subtraction.
"Right" is a rough comparison on 14 questions: enough to pick a default, not an accuracy figure. Two other models on Cloudflare's price
list had already been retired and answered `410`, which is why the model is a setting.

### First run with the real model

On 2026-12-23, with the finished app: 18 questions on the two reports, 5 on two short sample documents, and 10 on a research paper (the
[RAG paper](https://arxiv.org/abs/2005.11401), 19 pages). 5 of the 33 were follow-ups. This was a check that the parts work together. The
benchmark measures accuracy.

| Checked | Result |
|---|---|
| Quotes found in the document | 56 of 57 |
| Highlights on the right words, compared with the page by eye (each different quote once) | 51 of 51 |
| Questions the documents don't answer | 5 of 5 declined |
| Questions they do answer | 22 of 28 right, 4 declined, 2 wrong |
| Time | Search about 0.01 s, first words usually 0.6 to 1.0 s, 15 s in the worst case, waiting for the model |

After the checks were tightened, the same questions were asked again: the same 22 were right, 60 of 61 quotes were found, all 60 were highlighted
on the quoted words (compared by a script), and the only answer marked was the wrong 44.0.

The six misses are left as they are until the benchmark, because tuning on so few questions could make others worse:

- **Wrong, with a real quote:** 3M's operating margin for 2018 was given as 22.4%, which is the fourth quarter's. The year's was 22.0%.
- **Wrong, and marked as such:** a score from the paper's development set (44.0) instead of the test set (44.5). The quote skipped several table
  rows, so the answer was marked "quote not found".
- **Page not found (2):** Coca-Cola's number of employees, and a comparison of both companies where all ten passages came from one report.
- **Calculation not attempted (1):** Coca-Cola's free cash flow, which the report defines but doesn't state.
- **Declined although the table was found (1):** the follow-up to the question about that score.

**Why the models don't run inside the app.** Also tested, with a full CPU and 2 GB: embedding took 0.25 seconds per passage, reranking
20 passages took 2.3 seconds even with a smaller reranker, and memory reached 482 MB. A tenth of a CPU would be about ten times slower.

**Rules that keep it free:** no payment card is added to the Render, Neon or Cloudflare accounts, since Render charges for extra traffic if there is
one. The site-wide limits are checked before any model call.

**Ruled out:** Google Cloud Run and paid Gemini (both need a card), Gemini's free tier (its terms don't allow it for apps offered to people in
the EU, UK or Switzerland), and Hugging Face Docker Spaces (now needs a paid plan).

The demo has 5 filings from the benchmark's list, already processed: 3M 2018, Apple 2022, Microsoft 2023, Netflix 2022 and Nike 2021.
The sample questions were written for this project. Each was asked three times and is only used because it was right every time.

**Rehearsal, 2026-12-23.** On a development machine, with the settings above, a tenth of a CPU, 512 MB and a stand-in for Workers AI, and the site from
Cloudflare's local server (`wrangler dev`):

| Checked | Result |
|---|---|
| The five reports, added while the worker was busy | Ready after about 4 minutes, with the same numbers of pages and passages as in the local app |
| `smoke.py` | Passes. Right after a cold start of the container, the API answered after 18 s |
| The API stopped | The site opens, all samples work, and the line about the server appears after 2 s |
| The API started again | The open page finds it by itself |
| Another origin | The browser refuses it the API's answers, and refuses to show the site in a frame |
| Idle worker | No database query in a minute, from 90 s after its last work. An upload was then ready within 4 s |

**The live site, 2026-12-23.** With one visitor:

| Checked | Result |
|---|---|
| `smoke.py` | Passes |
| Waking up | The API answered 22 s after the first request. Tried once |
| An own question | The first source after about 2 s, its page about 1 s later |
| A small upload | Ready after 2.2 s |
| Memory | 166 of 512 MB after reading the five reports and these checks |
| A restart in the middle of a report | The worker went on at page 110 of 160 |
| A push to `main` | Render didn't deploy it, although that is switched on, so a deploy is started by hand |


## Order of work

Each step ends with something that works and is merged. The live link comes third so that it exists early.

0. **Hosting check:** a throwaway deployment that proves the risky parts work on the free plans: PyMuPDF in a child process,
   streaming, Neon, and embedding, reranking and chat on Workers AI, called from Render. Done 2026-12-22.
1. **Foundation:** tag v1, new database, upload, worker, crash tests, CI. Done 2026-12-22.
2. **Ask and cite:** passages, merged search, checked citations, page highlights, the new screen. Done 2026-12-23.
3. **Launch:** limits, deployment, daily check. The project can be shown from here on. Live since 2026-12-23:
   - Done: five demo filings and sample questions with recorded answers and highlighted pages.
   - Done: the worker polls rarely when idle and is woken by an upload, so that the database can sleep.
   - Changed: lower fixed limits instead of a shared daily model budget, and a limit on page images.
   - Accepted risk: a determined visitor can still keep the database awake.
   - Left: compare the real use with the [free limits](#hosting) after two days.
4. **Search benchmark:** part 1, the reranker, and final defaults.
5. **Answer benchmark:** part 2, then a README with final numbers.

## Left to the builder

Module layout, exact prompts, visual style, the fake model server, the judge model, and lease and batch sizes.
Any of these can change without asking.
