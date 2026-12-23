# Ask and Cite

Ask a question about a PDF. Every quote in the answer is checked against the document, and one click opens the page with
those words highlighted.

**[Open the live demo](https://ask-and-cite.kshitizj.workers.dev)**

[![A question about Nike's staff, its answer with a source, and next to it page 8 of Nike's annual report with the quoted words highlighted](docs/screenshot.png)](https://ask-and-cite.kshitizj.workers.dev)

The annual reports of 3M, Apple, Microsoft, Netflix and Nike are ready to ask about, or upload your own PDF. If the server is
asleep, it needs about half a minute. Three sample questions work even then.

## Answers you can check

Language models can make up quotes and numbers. Here the model must follow every claim with a short quote, and the server
checks the answer while it streams:

| What is checked | If it fails, the answer says |
|---|---|
| Is the quote in the document, word for word? | "quote not found" |
| Is every number in a quote, in the question, or in a sum that the server has done again? | "1,234: not in a quote" |
| Does every factual sentence have a source? | "no source" |

A real quote can still stand behind a wrong claim. That is why its page is one click away.

## First results

A first trial with 33 questions about annual reports, a research paper and two short documents:

| Checked | Result |
|---|---|
| Questions the documents answer | 22 of 28 right, 4 declined, 2 wrong |
| Questions they don't answer | 5 of 5 declined |
| Quotes found in the document | 56 of 57 |

That is too few questions to tune on, so a larger benchmark comes next. The [design document](docs/DESIGN.md#first-run-with-the-real-model)
explains every miss.

## How it works

```
React  ->  FastAPI: search -> model -> check quotes -> stream
              |
           Postgres (pgvector): PDFs, job queue, passages, vectors
              |
           Worker: claim -> read 10 pages -> split -> embed -> save -> next 10
```

- **Search:** by meaning (`bge-small` vectors) and by words, merged with reciprocal rank fusion. The ten best passages go to the
  answer model (`gemma-4-26b`).
- **One Postgres** holds the documents, the vectors, the keyword index and the job queue.
- **Workers can crash:** progress is saved every ten pages. When a worker is killed, another one carries on from there, and the
  result is the same. A test kills real processes to check it.
- **PDFs from strangers** are only opened in a child process with a time limit and a memory limit.
- **No accounts:** an upload is visible only to the visitor who sent it, and expires after 24 hours.
- **Free to run:** Cloudflare, Render and Neon, all without a payment card.

Built with Python, FastAPI, plain SQL, React, TypeScript and Tailwind, and about 1,000 automated tests. It reads PDFs with
text, not scans, up to 300 pages and 20 MB (10 MB in the live demo).

## Run it yourself

You need Docker and a free [Cloudflare](https://dash.cloudflare.com) account.

```bash
git clone https://github.com/kshitizj03/rag-pdf-chat
cd rag-pdf-chat
cp .env.example .env
```

Put your account ID and an API token with the "Workers AI" permission into `.env`, then start it:

```bash
docker compose up --build -d
```

Open http://localhost:3000 and upload a PDF. The first upload also downloads the embedding model. The tests need no
token: `docker compose run --rm --build test`.

[docs/DESIGN.md](docs/DESIGN.md) has the decisions, the measurements and how to [deploy your own](docs/DESIGN.md#hosting). The
earlier version is on the [`v1`](https://github.com/kshitizj03/rag-pdf-chat/tree/v1) branch.

## Licence

[AGPL-3.0](LICENSE), as required by PyMuPDF, which reads the PDFs.
