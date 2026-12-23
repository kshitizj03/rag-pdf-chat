import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";
import type { AnswerEvent, Citation } from "./answer";
import * as api from "./api";
import { resize, screenSize } from "./test-setup";

vi.mock("./api", async (original) => ({
  ...(await original<typeof api>()),
  isAwake: async () => true,
  listDocuments: vi.fn(),
  ask: vi.fn(),
  pageImage: vi.fn(),
  boxes: vi.fn(),
}));
const listDocuments = vi.mocked(api.listDocuments);
const ask = vi.mocked(api.ask);
const pageImage = vi.mocked(api.pageImage);
const boxes = vi.mocked(api.boxes);

const DOCUMENT: api.Document = {
  id: "d1",
  filename: "3M_2018_10K.pdf",
  size_bytes: 1000,
  page_count: 160,
  pages_done: 160,
  status: "ready",
  error: null,
  shared: false,
  delete_after: null,
};
const CITATION: Citation = {
  number: 1,
  document_id: "d1",
  filename: "3M_2018_10K.pdf",
  page: 39,
  passage: 0,
  pieces: ["Purchases of property", "(1,577)"],
  found: true,
};
const TRACE: AnswerEvent = {
  type: "trace",
  question: "What was 3M's capex in 2018?",
  hits: [
    { document_id: "d1", filename: "3M_2018_10K.pdf", page: 39, vector_rank: 3, keyword_rank: 1 },
    {
      document_id: "d1",
      filename: "3M_2018_10K.pdf",
      page: 60,
      vector_rank: 7,
      keyword_rank: null,
    },
  ],
  ms: { rewrite: 420, embed: 31, search: 12 },
};
const token = (text: string): AnswerEvent => ({ type: "token", text });
const cite = (change: Partial<Citation> = {}): AnswerEvent => ({
  type: "citation",
  ...CITATION,
  ...change,
});
const end = (problems: { no_source?: boolean; numbers?: string[] } = {}): AnswerEvent => ({
  type: "sentence",
  no_source: false,
  numbers: [],
  ...problems,
});
const DONE: AnswerEvent = { type: "done", declined: false, ms: { first_token: 640, total: 1900 } };

/** The next answer, whose events the test sends one after the other. */
function script() {
  let wake = () => {};
  const queue: AnswerEvent[] = [];
  let ended = false;
  ask.mockImplementationOnce(async function* ({ signal }) {
    signal.addEventListener("abort", () => wake());
    while (true) {
      while (queue.length) yield queue.shift() as AnswerEvent;
      if (signal.aborted) throw signal.reason;
      if (ended) return;
      await new Promise<void>((resolve) => {
        wake = resolve;
      });
    }
  });
  return async (...events: AnswerEvent[]) => {
    queue.push(...events);
    ended = events.some(({ type }) => type === "done" || type === "error");
    await act(async () => wake());
  };
}

function refuse(error: api.ApiError) {
  // biome-ignore lint/correctness/useYield: it is refused before the first event
  ask.mockImplementationOnce(async function* () {
    throw error;
  });
}

const box = () => screen.getByRole<HTMLTextAreaElement>("textbox", { name: "Your question" });
const button = (name: string | RegExp) => screen.getByRole<HTMLButtonElement>("button", { name });
/** In the closed drawer. */
const tick = (name: string) => screen.getByRole("checkbox", { name, hidden: true });
const answer = () => within(screen.getAllByRole("article").at(-1) as HTMLElement);
const spoken = () => document.getElementById("spoken")?.textContent;
const status = () => document.getElementById("answer-status")?.textContent;
const source = () => within(screen.getByRole("complementary", { name: "Source" }));

async function open(...documents: api.Document[]) {
  listDocuments.mockResolvedValue(documents);
  render(<App />);
  await act(async () => {});
}

async function put(question: string) {
  fireEvent.change(box(), { target: { value: question } });
  fireEvent.click(button("Ask"));
  await act(async () => {});
}

beforeEach(() => {
  listDocuments.mockReset();
  ask.mockReset();
  pageImage.mockReset().mockResolvedValue("blob:page");
  boxes.mockReset().mockResolvedValue([[0.1, 0.2, 0.5, 0.22]]);
  vi.spyOn(URL, "revokeObjectURL").mockReturnValue();
});

afterEach(() => {
  screenSize.wide = true;
});

test("the text appears while it streams, and is announced once per sentence", async () => {
  await open(DOCUMENT);
  const send = script();
  await put("What was the capex?");
  answer().getByRole("heading", { name: "What was the capex?" });
  await send(TRACE, token("It was $1,577"));
  answer().getByText("It was $1,577");
  expect(answer().queryByText("not checked")).toBeNull();
  expect(spoken()).toBe("");
  await send(token(" million"), cite(), token("."), end());
  expect(spoken()).toContain("It was $1,577 million (source 1).");
  await send(token(" Then"));
  expect(spoken()).not.toContain("Then");
});

test("a citation has a name, and opens its page with the words highlighted", async () => {
  await open(DOCUMENT);
  const send = script();
  await put("Capex?");
  await send(TRACE, token("It was $1,577 million"), cite());
  fireEvent.click(button("Source 1, 3M annual report 2018, page 39"));
  await act(async () => {});
  expect(pageImage).toHaveBeenCalledOnce();
  expect(pageImage.mock.calls[0].slice(0, 2)).toEqual(["d1", 39]);
  expect(boxes).toHaveBeenCalledOnce();
  expect(boxes.mock.calls[0].slice(0, 4)).toEqual([
    "d1",
    39,
    0,
    ["Purchases of property", "(1,577)"],
  ]);
  fireEvent.load(screen.getByRole("img", { name: "Page 39 of 3M annual report 2018" }));
  expect(document.querySelectorAll("mark")).toHaveLength(1);
  await send(token(" in 2018."), end(), DONE);
  answer().getByText(/in 2018\./);
});

test("every problem has words", async () => {
  await open(DOCUMENT);
  const send = script();
  await put("Capex?");
  await send(
    token("One"),
    cite({ found: false }),
    token("."),
    end(),
    token(" It was 10,858 and 7, so 7."),
    end({ numbers: ["10,858", "7", "7"] }),
    token(" It grew."),
    end({ no_source: true }),
    token(" That is 4.8%"),
    { type: "sum", expression: "1,577 / 32,765" },
    token("."),
    end(),
    DONE,
  );
  answer().getByText("quote not found");
  answer().getByText("10,858 and 7: not in a quote");
  answer().getByText("no source");
  answer().getByText("calculated: 1,577 / 32,765");
  expect(spoken()).toContain("quote not found");
  expect(spoken()).toContain("10,858 and 7: not in a quote");
  expect(spoken()).toContain("no source");
  expect(spoken()).toContain("calculated: 1,577 / 32,765");
});

test("a citation of a passage that doesn't exist can't be opened", async () => {
  await open(DOCUMENT);
  const send = script();
  await put("Capex?");
  await send(
    token("One"),
    cite({ document_id: null, filename: null, page: null, passage: null, found: false }),
    end(),
    DONE,
  );
  answer().getByText("quote not found");
  expect(answer().queryByRole("button", { name: /Source/ })).toBeNull();
});

test("an answer, a quote and a file name are shown as text", async () => {
  const html = "<img src=x onerror=alert(1)>";
  const link = "[click](http://example.com)";
  await open({ ...DOCUMENT, filename: html });
  const send = script();
  await put(html);
  await send(TRACE, token(`${html} ${link}`), cite({ filename: html, pieces: [html, link] }));
  answer().getByText(`${html} ${link}`);
  fireEvent.click(button(`Source 1, ${html}, page 39`));
  await act(async () => {});
  screen.getByText(`${html} ... ${link}`);
  expect(document.querySelector("img[src=x]")).toBeNull();
  expect(document.querySelector("a")).toBeNull();
});

test("Stop ends the stream, keeps the text, and another question can be asked", async () => {
  await open(DOCUMENT);
  const send = script();
  await put("Capex?");
  await send(TRACE, token("It was"));
  const { signal } = ask.mock.calls[0][0];
  fireEvent.click(button("Stop"));
  await act(async () => {});
  expect(signal.aborted).toBe(true);
  expect(signal.reason.name).toBe("AbortError");
  answer().getByText("It was");
  answer().getByText("Stopped.");
  answer().getByText("not checked"); // the server looks at a sentence when it is complete
  await send(token(" late"));
  expect(answer().queryByText(/late/)).toBeNull();
  script();
  await put("And in 2017?");
  expect(ask).toHaveBeenCalledTimes(2);
});

test("Stop works on a question that never gets an answer, and what comes late is dropped", async () => {
  await open(DOCUMENT);
  let late = () => {};
  ask.mockImplementationOnce(async function* () {
    await new Promise<void>((resolve) => {
      late = resolve;
    });
    yield token("too late");
  });
  await put("One?");
  fireEvent.click(button("Stop"));
  const send = script();
  await put("Two?");
  await act(async () => late());
  await send(token("on time"), end(), DONE);
  answer().getByText("on time");
  expect(screen.queryByText(/too late/)).toBeNull();
});

test("a follow-up sends the last 3 turns", async () => {
  await open(DOCUMENT);
  for (const n of [1, 2, 3, 4]) {
    const send = script();
    await put(`Question ${n}`);
    await send(token(`Answer ${n}`), cite(), token("."), end(), DONE);
  }
  script();
  await put("Question 5");
  expect(ask.mock.calls[0][0].history).toEqual([]);
  expect(ask.mock.calls[4][0].history).toEqual(
    [2, 3, 4].map((n) => ({ question: `Question ${n}`, answer: `Answer ${n}.` })),
  );
});

test("a follow-up sends only the turns whose answer is complete", async () => {
  await open(DOCUMENT);
  let send = script();
  await put("Finished?");
  await send(token("Yes."), end(), DONE);
  send = script();
  await put("Stopped?");
  await send(token("It was"));
  fireEvent.click(button("Stop"));
  await act(async () => {});
  send = script();
  await put("Failed?");
  await send(token("It is"), { type: "error", detail: "It broke.", request_id: "r1" });
  script();
  await put("And before?");
  expect(ask.mock.calls[3][0].history).toEqual([{ question: "Finished?", answer: "Yes." }]);
});

test("a refused question stays in the box, with the server's message", async () => {
  await open(DOCUMENT);
  refuse(new api.ApiError(429, "You have asked 20 questions today. Come back tomorrow."));
  await put("Capex?");
  expect(screen.getByRole("alert").textContent).toBe(
    "You have asked 20 questions today. Come back tomorrow.",
  );
  expect(box().value).toBe("Capex?");
  expect(screen.queryByRole("article")).toBeNull();
  script();
  fireEvent.click(button("Ask"));
  await act(async () => {});
  expect(screen.queryByRole("alert")).toBeNull();
  expect(box().value).toBe("");
});

test("a refused question doesn't announce the answer before it again", async () => {
  await open(DOCUMENT);
  const send = script();
  await put("Capex?");
  await send(token("It was 1."), end(), token(" Then"));
  fireEvent.click(button("Stop"));
  expect(spoken()).toBe("It was 1.");
  refuse(new api.ApiError(429, "You have asked 20 questions today."));
  await put("And in 2017?");
  answer().getByText("Stopped.");
  expect(spoken()).toBe("");
  expect(status()).toBe("");
});

test("one short text announces the search, a stop, and a sentence that isn't checked", async () => {
  await open(DOCUMENT);
  let send = script();
  await put("One?");
  expect(status()).toBe("Searching the documents.");
  await send(TRACE, token("It was 1."), end());
  fireEvent.click(button("Stop"));
  expect(status()).toBe("Stopped.");

  send = script();
  await put("Two?");
  expect(status()).toBe("Searching the documents.");
  await send(token("It was"));
  fireEvent.click(button("Stop"));
  expect(status()).toBe("Stopped. The last sentence is not checked.");

  send = script();
  await put("Three?");
  await send(token("It was"), { type: "error", detail: "Broken.", request_id: null });
  expect(status()).toBe("The last sentence is not checked."); // the error is an alert

  send = script();
  await put("Four?");
  await send(token("It was 1."), end(), DONE);
  expect(status()).toBe("");
});

test("a complete answer opens its first found source, and leaves the focus", async () => {
  await open(DOCUMENT);
  const send = script();
  await put("Capex?");
  box().focus();
  await send(token("One"), cite({ found: false }), cite({ number: 2, page: 60 }));
  await send(cite({ number: 3 }), token("."), end());
  expect(pageImage).not.toHaveBeenCalled();
  await send(DONE);
  source().getByRole("heading", { name: /^Page 60,/ });
  expect(button(/^Source 2,/).ariaCurrent).toBe("true");
  expect(document.activeElement).toBe(box());
  fireEvent.load(screen.getByRole("img"));
  expect(
    source()
      .getByText(/^Highlighted/)
      .closest("[aria-live]")?.ariaLive,
  ).toBe("off");

  // closed from inside, it leaves the focus on its citation
  source().getByRole("button", { name: "Close" }).focus();
  fireEvent.click(source().getByRole("button", { name: "Close" }));
  expect(document.activeElement).toBe(button(/^Source 2,/));
  fireEvent.click(button(/^Source 2,/));
  await act(async () => {});
  fireEvent.load(screen.getByRole("img"));
  expect(
    source()
      .getByText(/^Highlighted/)
      .closest("[aria-live]")?.ariaLive,
  ).toBe("polite");
});

test("no source opens by itself on a small screen", async () => {
  screenSize.wide = false;
  await open(DOCUMENT);
  const send = script();
  await put("Capex?");
  await send(token("One"), cite(), end(), DONE);
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("no source opens by itself after Stop, an error, a declined answer or a lost quote", async () => {
  await open(DOCUMENT);
  let send = script();
  await put("One?");
  await send(token("One"), cite(), end());
  fireEvent.click(button("Stop"));
  await act(async () => {});
  const endings: AnswerEvent[][] = [
    [cite(), end(), { type: "error", detail: "Broken.", request_id: null }],
    [cite(), end(), { ...DONE, declined: true }],
    [cite({ found: false }), end(), DONE],
  ];
  for (const events of endings) {
    send = script();
    await put("Next?");
    await send(token("Text"), ...events);
  }
  expect(pageImage).not.toHaveBeenCalled();
});

test("the source panel stays as the reader left it while the answer ran", async () => {
  await open(DOCUMENT);
  let send = script();
  await put("One?");
  await send(token("One"), cite(), cite({ number: 2, page: 60 }));
  fireEvent.click(button(/^Source 2,/));
  await send(end(), DONE);
  source().getByRole("heading", { name: /^Page 60,/ });

  send = script();
  await put("Two?");
  await send(token("One"), cite({ number: 3, page: 70 }));
  fireEvent.click(source().getByRole("button", { name: "Close" }));
  await send(end(), DONE);
  expect(source().queryByRole("heading")).toBeNull();

  // closed before the question, it opens again
  send = script();
  await put("Three?");
  await send(token("One"), cite({ number: 4, page: 80 }), end(), DONE);
  source().getByRole("heading", { name: /^Page 80,/ });
});

test("a source that opened by itself makes way for the next answer's", async () => {
  await open(DOCUMENT);
  let send = script();
  await put("One?");
  await send(token("One"), cite(), end(), DONE);
  source().getByRole("heading", { name: /^Page 39,/ });
  source().getByRole("button", { name: "Enlarge" }).focus();
  send = script();
  await put("Two?");
  await send(token("Two"), cite({ number: 2, page: 60 }), end(), DONE);
  source().getByRole("heading", { name: /^Page 60,/ });
  expect(document.activeElement).toBe(source().getByRole("button", { name: "Enlarge" }));

  // nothing to show instead
  const endings: AnswerEvent[][] = [
    [cite({ page: 70 }), end(), { type: "error", detail: "Broken.", request_id: null }],
    [cite({ page: 70 }), end(), { ...DONE, declined: true }],
    [cite({ page: 70, found: false }), end(), DONE],
  ];
  for (const events of endings) {
    send = script();
    await put("Next?");
    await send(token("Text"), ...events);
    source().getByRole("heading", { name: /^Page 60,/ });
  }

  // a click on its citation makes it the reader's
  fireEvent.click(button(/^Source 2,/));
  send = script();
  await put("Three?");
  await send(token("Three"), cite({ number: 3, page: 80 }), end(), DONE);
  source().getByRole("heading", { name: /^Page 60,/ });
});

test("a source that opened by itself closes on a small screen, without taking the focus", async () => {
  await open(DOCUMENT);
  const send = script();
  await put("Capex?");
  await send(token("One"), cite(), end(), DONE);
  box().focus();
  fireEvent.change(box(), { target: { value: "And in" } });
  act(() => resize(false));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.activeElement).toBe(box());
  expect(box().value).toBe("And in");
  act(() => resize(true));
  expect(source().queryByRole("heading")).toBeNull();
  // the reader's own stays open
  fireEvent.click(button(/^Source 1,/));
  act(() => resize(false));
  screen.getByRole("dialog", { name: "Source" });
});

test("trying a source again that opened by itself makes it the reader's", async () => {
  pageImage.mockRejectedValueOnce(new api.ApiError(503, "Busy."));
  await open(DOCUMENT);
  let send = script();
  await put("One?");
  await send(token("One"), cite(), end(), DONE);
  expect(source().getByText("Busy.").closest("[aria-live]")?.ariaLive).toBe("off");
  fireEvent.click(source().getByRole("button", { name: "Try again" }));
  await act(async () => {});
  fireEvent.load(screen.getByRole("img"));
  expect(
    source()
      .getByText(/^Highlighted/)
      .closest("[aria-live]")?.ariaLive,
  ).toBe("polite");
  send = script();
  await put("Two?");
  await send(token("Two"), cite({ number: 2, page: 60 }), end(), DONE);
  source().getByRole("heading", { name: /^Page 39,/ });
});

test("a document that is gone leaves the list", async () => {
  await open(DOCUMENT, { ...DOCUMENT, id: "d2", filename: "gone.pdf" });
  listDocuments.mockResolvedValue([DOCUMENT]);
  refuse(new api.ApiError(404, "No such document."));
  await put("Capex?");
  expect(screen.getByRole("alert").textContent).toMatch(/no longer available/);
  expect(screen.queryByText("gone.pdf")).toBeNull();
  expect(box().value).toBe("Capex?");
  script();
  fireEvent.click(button("Ask"));
  await act(async () => {});
  expect(ask.mock.calls[1][0].documentIds).toEqual(["d1"]);
});

test("the only document being gone doesn't lose the question", async () => {
  await open(DOCUMENT);
  listDocuments.mockResolvedValue([]);
  refuse(new api.ApiError(404, "No such document."));
  await put("Capex?");
  screen.getByRole("alert");
  screen.getByText("There is no document to search. Upload a PDF first.");
  expect(box().value).toBe("Capex?");
});

test("an old list after a document was gone doesn't replace a newer one", async () => {
  await open(DOCUMENT);
  let late = (_: api.Document[]) => {};
  listDocuments.mockReturnValueOnce(
    new Promise((resolve) => {
      late = resolve;
    }),
  );
  listDocuments.mockResolvedValue([DOCUMENT, { ...DOCUMENT, id: "new", filename: "new.pdf" }]);
  for (const question of ["One?", "Two?"]) {
    refuse(new api.ApiError(404, "No such document."));
    await put(question);
  }
  await act(async () => late([DOCUMENT]));
  tick("new.pdf");
});

test("an answer that breaks off keeps its text and says why", async () => {
  await open(DOCUMENT);
  const send = script();
  await put("Capex?");
  await send(TRACE, token("It was"), {
    type: "error",
    detail: "The answer model isn't available right now.",
    request_id: "r1",
  });
  answer().getByText("It was");
  expect(answer().getByRole("alert").textContent).toBe(
    "The answer model isn't available right now. (Request r1)",
  );
  button("Ask");
});

test("only ticked documents that are ready are searched, and there has to be one", async () => {
  await open(
    DOCUMENT,
    { ...DOCUMENT, id: "d2", filename: "two.pdf" },
    {
      ...DOCUMENT,
      id: "d3",
      filename: "three.pdf",
      status: "processing",
    },
  );
  fireEvent.click(tick("two.pdf"));
  script();
  await put("Capex?");
  expect(ask.mock.calls[0][0].documentIds).toEqual(["d1"]);
  fireEvent.click(button("Stop"));
  fireEvent.click(tick("3M annual report 2018"));
  screen.getByText("You can ask as soon as your document has been read.");
  await put("Again?");
  expect(ask).toHaveBeenCalledOnce();
  expect(box().value).toBe("Again?");
});

test("Enter asks, and Shift with Enter or an unfinished word doesn't", async () => {
  await open(DOCUMENT);
  script();
  fireEvent.change(box(), { target: { value: "Capex?" } });
  fireEvent.keyDown(box(), { key: "Enter", shiftKey: true });
  fireEvent.keyDown(box(), { key: "Enter", isComposing: true });
  expect(ask).not.toHaveBeenCalled();
  fireEvent.keyDown(box(), { key: "Enter" });
  await act(async () => {});
  expect(ask).toHaveBeenCalledOnce();
});

test("How this was found lists the passages, their ranks and the times", async () => {
  await open(DOCUMENT);
  const send = script();
  await put("And in 2018?");
  await send(TRACE, token("It was 1."), end(), DONE);
  const found = within(
    answer()
      .getByText(/^How this was found/)
      .closest("details") as HTMLElement,
  );
  found.getByText("How this was found (1.9 s)");
  const rows = found
    .getAllByRole("row", { hidden: true })
    .map((row) => [...row.children].map((cell) => cell.textContent));
  expect(rows).toEqual([
    ["Document", "Page", "Rank by meaning", "Rank by words"],
    ["3M annual report 2018", "39", "3", "1"],
    ["3M annual report 2018", "60", "7", "not in top 30"],
  ]);
  found.getByText("What was 3M's capex in 2018?");
  for (const time of ["420 ms", "31 ms", "12 ms", "640 ms", "1.9 s"]) found.getByText(time);
});

test("a question searched as it was asked isn't repeated", async () => {
  await open(DOCUMENT);
  const send = script();
  await put(" What was 3M's capex in 2018? ");
  await send(TRACE);
  expect(answer().queryByText("Searched for")).toBeNull();
});

test("under every answer it says what the check proves", async () => {
  await open(DOCUMENT);
  const send = script();
  await put("Capex?");
  await send(TRACE, token("The documents don't say."), end(), { ...DONE, declined: true });
  answer().getByText("Quotes are checked word for word. Whether they support the claim is not.");
});

test("the progress of the first document is shown where the answers will be", async () => {
  await open({ ...DOCUMENT, status: "processing", pages_done: 41 });
  screen.getByText("3M_2018_10K.pdf is being read: page 41 of 160.");
  screen.getByText("You can ask as soon as your document has been read.");
});

test("a document whose reading hasn't begun, or has just begun, is not at a page yet", async () => {
  await open({ ...DOCUMENT, status: "queued", page_count: null, pages_done: 0 });
  screen.getByText("3M_2018_10K.pdf is waiting to be read.");
  cleanup();
  await open({ ...DOCUMENT, status: "processing", page_count: null, pages_done: 0 });
  screen.getByText("3M_2018_10K.pdf is being read.");
});

test("without a document the screen explains itself, and there is nothing to ask", async () => {
  await open();
  screen.getByRole("heading", { name: "Ask and Cite" });
  screen.getByRole("heading", { name: "Ask a PDF, then check the answer on its page" });
  screen.getByText("Upload a PDF and ask about it. Every quote in the answer opens its page.");
  screen.getByRole("heading", { name: "Documents to search" });
  expect(screen.queryByRole("textbox")).toBeNull();
});
