import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";
import { firstFound } from "./answer";
import type { Document } from "./api";
import { playSample, SAMPLES } from "./samples";
import { screenSize } from "./test-setup";

const STARTING = /^The server was asleep and is starting\./;
const AWAY = /^Live questions aren't available right now\. The sample questions still work\./;
const REPORT: Document = {
  id: firstFound(playSample(SAMPLES[0]))?.document_id ?? "", // the first sample's own report
  filename: "3M_2018_10K.pdf",
  size_bytes: 1000,
  page_count: 160,
  pages_done: 160,
  status: "ready",
  error: null,
  shared: true,
  delete_after: null,
};
const UPLOAD: Document = { ...REPORT, id: "mine", filename: "mine.pdf", shared: false };

type Call = { path: string; method: string; body: unknown };
let calls: Call[];
let answers: Record<string, () => Response | Promise<Response>>;
const json = (body: unknown, status = 200) => Response.json(body, { status });
const down = () => Promise.reject(new TypeError("Failed to fetch"));

/** An API that is awake, has the example reports, and answers questions with `events`. */
function serve(...events: [string, object][]) {
  answers = {
    "/api/health": () => json({ status: "ok" }),
    "/api/visitors": () => json({ token: "t" }, 201),
    "/api/documents": () => json([REPORT]),
    "/api/questions": () =>
      new Response(
        events.map(([type, data]) => `event: ${type}\ndata: ${JSON.stringify(data)}\n\n`).join(""),
      ),
  };
}

beforeEach(() => {
  vi.useFakeTimers();
  localStorage.clear();
  calls = [];
  answers = {}; // every request fails
  vi.stubGlobal("fetch", async (url: string, init: RequestInit = {}) => {
    const path = new URL(url).pathname;
    calls.push({ path, method: init.method ?? "GET", body: init.body });
    return (answers[path] ?? down)();
  });
  vi.spyOn(URL, "revokeObjectURL").mockReturnValue();
});

afterEach(() => {
  screenSize.wide = true;
  vi.useRealTimers();
});

const wait = (ms = 0) => act(() => vi.advanceTimersByTimeAsync(ms));
const button = (name: string | RegExp) => screen.getByRole<HTMLButtonElement>("button", { name });
const sample = (n: number) => button(new RegExp(`^${SAMPLES[n].question.replace("?", "\\?")}`));
const headline = () => screen.queryByRole("heading", { name: /^Ask a PDF/ });
const visible = (text: RegExp) =>
  screen.queryAllByText(text).filter(({ className }) => !className.includes("sr-only"));
const asked = () =>
  calls
    .filter(({ path }) => path === "/api/questions")
    .map(({ body }) => JSON.parse(body as string));

async function open() {
  render(<App />);
  await wait();
}

async function pick(n: number) {
  fireEvent.click(sample(n));
  await wait();
}

async function put(question: string) {
  fireEvent.change(screen.getByRole("textbox"), { target: { value: question } });
  fireEvent.click(button("Ask"));
  await wait();
}

const [NIKE, TESLA] = ["Nike", "Tesla"].map((name) =>
  SAMPLES.findIndex(({ question }) => question.includes(name)),
);
const LIVE: [string, object][] = [
  ["token", { text: "Live words." }],
  ["sentence", { no_source: false, numbers: [] }],
  ["done", { declined: false, ms: { first_token: 1, total: 2 } }],
];
/** For each article, whether the other samples stand in it. */
const listed = () =>
  screen
    .getAllByRole("article")
    .map((article) => !!within(article).queryByRole("list", { name: "Sample questions" }));
const FIRST = firstFound(playSample(SAMPLES[0]));

test("the recorded samples are complete", () => {
  const pages = Object.keys(import.meta.glob("../public/samples/*.png"));
  expect(SAMPLES).toHaveLength(5);
  for (const sample of SAMPLES) {
    expect(playSample(sample).state).toBe("done");
    for (const event of sample.events) {
      if (event.type !== "citation") continue;
      expect(event.found).toBe(true);
      expect(event.recorded?.boxes.length).toBeGreaterThan(0);
      expect(pages).toContain(`../public${event.recorded?.image}`);
    }
  }
  expect(FIRST).toBeDefined(); // the start screen shows its page
});

test("a sample question shows its recorded answer without the API", async () => {
  await open();
  await pick(0);
  expect(headline()).toBeNull();
  const answer = within(screen.getByRole("article"));
  answer.getByText("Recorded answer");
  answer.getByText(/^Recorded on \d+ \w+ \d{4} with ./);
  const heading = answer.getByRole("heading", { name: SAMPLES[0].question });
  expect(document.activeElement).toBe(heading);

  const image = screen.getByRole("img", { name: `Page ${FIRST?.page} of ${FIRST?.filename}` });
  expect(image.getAttribute("src")).toBe(FIRST?.recorded?.image);
  fireEvent.load(image);
  expect(document.querySelectorAll("mark")).toHaveLength(FIRST?.recorded?.boxes.length ?? 0);

  // the same page once more, in a new image: the old one wouldn't load again
  fireEvent.click(button(/^Source 1,/));
  expect(document.querySelector("mark")).toBeNull();
  expect(screen.getByRole("img")).not.toBe(image);
  fireEvent.load(screen.getByRole("img"));
  expect(document.querySelectorAll("mark")).toHaveLength(FIRST?.recorded?.boxes.length ?? 0);
  expect(new Set(calls.map(({ path }) => path))).toEqual(new Set(["/api/health"]));
});

test("a sample never stands beside the page of another one", async () => {
  await open();
  const source = () => within(screen.getByRole("complementary", { name: "Source" }));
  await pick(0);
  fireEvent.click(button(/^Source 2,/)); // opened by the reader
  await pick(TESLA);
  expect(source().queryByRole("heading")).toBeNull();
  await pick(NIKE);
  const page = firstFound(playSample(SAMPLES[NIKE]))?.page;
  source().getByRole("heading", { name: `Page ${page}` });
});

test("a sample without a quote closes the page that opened by itself", async () => {
  await open();
  await pick(0);
  await pick(TESLA);
  expect(
    within(screen.getByRole("complementary", { name: "Source" })).queryByRole("heading"),
  ).toBeNull();
});

test("the second click of a double click does nothing", async () => {
  serve();
  await open();
  await pick(0);
  fireEvent.click(button("Ask it live"), { detail: 2 });
  fireEvent.click(sample(1), { detail: 2 });
  await wait();
  expect(asked()).toEqual([]);
  expect(screen.getAllByRole("article")).toHaveLength(1);
});

test("every sample is announced as recorded", async () => {
  await open();
  for (const n of [0, 1]) {
    await pick(n);
    screen.getByRole("heading", { name: SAMPLES[n].question, description: "Recorded answer" });
    expect(document.activeElement?.textContent).toBe(SAMPLES[n].question);
  }
});

test("the other samples follow a recorded answer, until all have been opened", async () => {
  await open();
  for (const n of SAMPLES.keys()) await pick(n);
  expect(screen.getAllByText("Recorded answer")).toHaveLength(SAMPLES.length);
  expect(screen.queryByRole("list", { name: "Sample questions" })).toBeNull();
});

test("a recorded answer opens no dialog on a small screen, but its citation does", async () => {
  screenSize.wide = false;
  await open();
  await pick(0);
  expect(screen.queryByRole("dialog")).toBeNull();
  fireEvent.click(button(/^Source 1,/));
  within(screen.getByRole("dialog")).getByRole("img");
});

test("a recorded answer can be asked live, once the API answers", async () => {
  await open();
  await pick(0);
  const live = () => button("Ask it live");
  expect(live().ariaDisabled).toBe("true");
  const reason = () => document.getElementById(live().getAttribute("aria-describedby") ?? "");
  expect(reason()?.textContent).toBe("You can ask it live as soon as the server has started.");
  fireEvent.click(live());
  await wait();
  expect(calls.some(({ path }) => path !== "/api/health")).toBe(false);

  serve(...LIVE);
  await wait(10_000);
  expect(live().ariaDisabled).toBe("false");
  expect(reason()?.textContent).toBe("Searches the example reports.");
  fireEvent.click(live());
  await wait();
  // without the recorded answer as history: the question makes sense alone
  expect(asked()).toEqual([
    { question: SAMPLES[0].question, history: [], document_ids: [REPORT.id] },
  ]);
  const [recorded, answered] = screen.getAllByRole("article").map((article) => within(article));
  recorded.getByText("Recorded answer");
  answered.getByText("Live words.");
  expect(answered.queryByText("Recorded answer")).toBeNull();
  // the way to the others
  answered.getByRole("list", { name: "Sample questions" });
  expect(recorded.queryByRole("list")).toBeNull();

  // in the history once, as it was answered live
  await put("And in 2017?");
  expect(asked().at(-1).history).toEqual([
    { question: SAMPLES[0].question, answer: "Live words." },
  ]);
  expect(listed()).toEqual([false, false, true]);
});

test("the samples are listed below the last answer only, once it is finished", async () => {
  serve(...LIVE);
  await open();
  await pick(0);
  expect(listed()).toEqual([true]);
  let finish = (_: Response) => {};
  const answer = answers["/api/questions"];
  answers["/api/questions"] = () =>
    new Promise((resolve) => {
      finish = resolve;
    });
  await put("What else?");
  expect(listed()).toEqual([false, false]);
  await act(async () => finish(await answer()));
  expect(listed()).toEqual([false, true]);

  // refused, it leaves the last answer as it was, and an answer that breaks off is the last one
  answers["/api/questions"] = () => json({ detail: "Daily limit." }, 429);
  await put("And now?");
  screen.getByRole("alert");
  expect(listed()).toEqual([false, true]);
  serve(["error", { detail: "The answer model isn't available right now.", request_id: "r" }]);
  fireEvent.click(button("Ask"));
  await wait();
  expect(listed()).toEqual([false, false, true]);
  expect(screen.getAllByRole("list", { name: "Sample questions" })).toHaveLength(1);
});

test("a follow-up to a recorded answer sends it along", async () => {
  serve();
  await open();
  await pick(TESLA);
  await put("And in 2021?");
  expect(asked()[0].history).toEqual([
    { question: SAMPLES[TESLA].question, answer: "The documents don't say." },
  ]);
});

test("a sample can be asked live if its own reports are there", async () => {
  serve(...LIVE);
  await open();
  await pick(0);
  await pick(NIKE);
  await pick(TESLA);
  const disabled = screen
    .getAllByRole("button", { name: "Ask it live" })
    .map((b) => b.ariaDisabled);
  expect(disabled).toEqual(["false", "true", "false"]);
  screen.getByText("A report it needs isn't available right now.");
});

test("says that the server is starting", async () => {
  await open();
  expect(visible(STARTING)).toHaveLength(0); // it may only be slow
  await wait(2000);
  expect(visible(STARTING)).toHaveLength(1);
  fireEvent.click(button("Upload a PDF"));
  expect(screen.getByRole("alert").textContent).toBe(
    "You can upload a PDF as soon as the server has started.",
  );
  const files = [new File(["%PDF-1.7"], "mine.pdf")];
  fireEvent.drop(document.body, { dataTransfer: { files, types: ["Files"] } });
  await wait();
  expect(calls.some(({ method }) => method === "POST")).toBe(false);
  await pick(0);
  expect(visible(STARTING)).toHaveLength(1);
  expect(screen.queryByRole("checkbox")).toBeNull();

  serve();
  await wait(10_000);
  expect(screen.queryByText(STARTING)).toBeNull();
  expect(screen.queryByRole("alert")).toBeNull();
  screen.getByRole("checkbox", { name: REPORT.filename });
  screen.getByText("Searches 1 document.");
});

test("a browser without the newest functions finds the server too", async () => {
  vi.stubGlobal("AbortSignal", { prototype: AbortSignal.prototype });
  serve();
  await open();
  await pick(0);
  screen.getByRole("checkbox", { name: REPORT.filename });
});

test("an API that answers at once is never called asleep", async () => {
  serve();
  await open();
  await wait(130_000);
  expect(screen.queryByText(STARTING)).toBeNull();
  expect(screen.queryByText(AWAY)).toBeNull();
  expect(calls.filter(({ path }) => path === "/api/health")).toHaveLength(1);
});

test.each([
  ["that fails", down],
  ["without its database", () => json({}, 503)],
  ["that never ends", () => new Promise<never>(() => {})],
])("gives up after two minutes of asking a server %s", async (_, health) => {
  answers["/api/health"] = health;
  await open();
  await wait(119_000);
  expect(visible(STARTING)).toHaveLength(1);
  await wait(1000);
  expect(screen.queryByText(STARTING)).toBeNull();
  expect(visible(AWAY)).toHaveLength(1);
  const { length } = calls;
  await wait(600_000);
  expect(calls).toHaveLength(length);
  await pick(0);
  expect(button("Ask it live").ariaDisabled).toBe("true");
  expect(visible(AWAY)).toHaveLength(1);
});

test("offers the samples when a limit is reached or the model is away", async () => {
  serve();
  answers["/api/documents"] = () => json([REPORT, UPLOAD]);
  await open();
  const offered = () => screen.queryByRole("list", { name: "Sample questions" });
  const refuse = (status: number, detail: string) => {
    answers["/api/questions"] = () => json({ detail, request_id: "r" }, status);
  };
  refuse(409, "No documents are ready to search.");
  await put("Capex?");
  expect(offered()).toBeNull(); // the server works
  refuse(503, "The answer model isn't available right now.");
  fireEvent.click(button("Ask"));
  await wait();
  expect(offered()).not.toBeNull();
  refuse(429, "This demo has reached its daily limit. Try again tomorrow.");
  fireEvent.click(button("Ask"));
  await wait();
  expect(screen.getByRole("alert").textContent).toMatch(/daily limit/);
  await pick(0);
  expect(screen.queryByRole("alert")).toBeNull();
  screen.getByText("Recorded answer");
});

test("offers the samples when an answer breaks off", async () => {
  serve(["error", { detail: "The answer model isn't available right now.", request_id: "r" }]);
  answers["/api/documents"] = () => json([UPLOAD]);
  await open();
  await put("Capex?");
  screen.getByRole("list", { name: "Sample questions" });
});

test("a live question that is refused isn't put in the box", async () => {
  serve();
  await open();
  await pick(0);
  answers["/api/questions"] = () => json({ detail: "Daily limit." }, 429);
  fireEvent.click(button("Ask it live"));
  await wait();
  expect(screen.getByRole("alert").textContent).toBe("Daily limit.");
  expect(screen.getByRole<HTMLTextAreaElement>("textbox").value).toBe("");
  expect(screen.getAllByRole("list", { name: "Sample questions" })).toHaveLength(1);
});

test("the start screen stays although example reports exist, until the first upload", async () => {
  serve();
  await open();
  expect(headline()).not.toBeNull();
  expect(screen.queryByRole("checkbox")).toBeNull();
  screen.getByRole("img"); // the example page
  answers["/api/documents"] = () =>
    json(calls.at(-1)?.method === "POST" ? UPLOAD : [UPLOAD, REPORT]);
  const input = document.querySelector("input[type=file]") as HTMLInputElement;
  fireEvent.change(input, { target: { files: [new File(["%PDF-1.7"], "mine.pdf")] } });
  await wait();
  expect(headline()).toBeNull();
  screen.getByRole("checkbox", { name: "mine.pdf" });
});

const main = () => screen.getByRole("main");
/** What scrolls in the chat. A focus around it would take Page Down away from it. */
const scroller = () => {
  expect(main().hasAttribute("tabindex")).toBe(false);
  return main().querySelector(".overflow-y-auto");
};
const box = () => screen.getByRole<HTMLTextAreaElement>("textbox");
const type = (value: string) => fireEvent.change(box(), { target: { value } });

test("asks again after giving up when the visitor wants it", async () => {
  await open();
  await wait(120_000);
  button("Try again").focus();
  fireEvent.click(button("Try again"));
  expect(visible(STARTING)).toHaveLength(1);
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  expect(document.activeElement).toBe(main());
  await wait(120_000);
  expect(visible(AWAY)).toHaveLength(1);

  await pick(0); // the chat has the button too
  serve();
  fireEvent.click(button("Try again"));
  await wait();
  screen.getByRole("checkbox", { name: REPORT.filename });
  expect(screen.queryByText(AWAY)).toBeNull();
  expect(document.activeElement).toBe(scroller());
});

test.each([
  ["the tab is looked at again", () => fireEvent(document, new Event("visibilitychange"))],
  ["the browser is online again", () => fireEvent(window, new Event("online"))],
])("asks once more after giving up when %s", async (_, happens) => {
  await open();
  await wait(120_000);
  const { length } = calls;
  happens();
  await wait(60_000);
  expect(calls).toHaveLength(length + 1);
  expect(visible(AWAY)).toHaveLength(1);
  serve();
  happens();
  await wait();
  expect(screen.queryByText(AWAY)).toBeNull();
  expect(button("Upload a PDF").ariaDisabled).toBe("false");
});

/** Shows the start screen, and later an own document from an earlier visit. */
async function openBeforeOwnDocument() {
  serve();
  let arrive = (_: Response) => {};
  answers["/api/documents"] = () =>
    new Promise((resolve) => {
      arrive = resolve;
    });
  await open();
  return () => act(async () => arrive(json([UPLOAD, REPORT])));
}

test("the focus moves on when the start screen goes away by itself", async () => {
  const arrive = await openBeforeOwnDocument();
  sample(1).focus();
  await arrive();
  expect(headline()).toBeNull();
  expect(document.activeElement).toBe(scroller());
});

test("a question half typed on the start screen goes on in the chat", async () => {
  const arrive = await openBeforeOwnDocument();
  box().focus();
  type("What is");
  box().setSelectionRange(4, 4);
  await arrive();
  expect(headline()).toBeNull();
  expect(box().value).toBe("What is");
  expect(box().selectionStart).toBe(4);
  expect(document.activeElement).toBe(box());
});

test("the focus stays on the page when nothing on the start screen had it", async () => {
  const arrive = await openBeforeOwnDocument();
  await arrive();
  expect(document.activeElement).toBe(document.body);
});

test("a visitor's own question can be asked on the start screen", async () => {
  serve(...LIVE);
  const others = [1, 2, 3, 4].map((n) => ({ ...REPORT, id: `r${n}`, filename: `r${n}.pdf` }));
  answers["/api/documents"] = () => json([REPORT, ...others]);
  await open();
  expect(document.activeElement).toBe(document.body);
  expect(box().placeholder).toBe("Ask your own question about the five reports");
  screen.getByRole("textbox", { name: "Ask your own question about the five reports" });
  expect(box().maxLength).toBe(500);
  expect(button("Ask").ariaDisabled).toBe("true");
  box().focus();
  type("What did 3M sell?");
  fireEvent.keyDown(box(), { key: "Enter", shiftKey: true });
  await wait();
  expect(asked()).toEqual([]);
  fireEvent.keyDown(box(), { key: "Enter" });
  await wait();
  expect(asked()).toEqual([
    {
      question: "What did 3M sell?",
      history: [],
      document_ids: [REPORT, ...others].map(({ id }) => id),
    },
  ]);
  expect(headline()).toBeNull();
  screen.getByRole("heading", { name: "What did 3M sell?" });
  within(screen.getByRole("article")).getByText("Live words.");
  expect(box().value).toBe("");
  expect(document.activeElement).toBe(box());
});

test("asked with the button, the focus stays on it, and the first source opens", async () => {
  serve(["citation", { ...FIRST, recorded: undefined }], ...LIVE);
  await open();
  type("What did 3M sell?");
  button("Ask").focus();
  fireEvent.click(button("Ask"));
  await wait();
  expect(document.activeElement).toBe(button("Ask"));
  within(screen.getByRole("complementary", { name: "Source" })).getByRole("heading", {
    name: `Page ${FIRST?.page}`,
  });
});

test("a refused question from the start screen stays in the box", async () => {
  serve();
  answers["/api/questions"] = () => json({ detail: "Daily limit." }, 429);
  await open();
  await put("Capex?");
  expect(screen.getByRole("alert").textContent).toBe("Daily limit.");
  expect(box().value).toBe("Capex?");
  screen.getByRole("list", { name: "Sample questions" });
});

test("while the server starts, a question can be typed but not asked", async () => {
  await open();
  await wait(2000);
  screen.getByRole("textbox", {
    name: "Ask your own question about these reports",
    description: STARTING,
  });
  type("Capex?");
  expect(button("Ask").ariaDisabled).toBe("true");
  fireEvent.click(button("Ask"));
  await wait();
  expect(headline()).not.toBeNull();
  await pick(0);
  expect(box().value).toBe("Capex?");
});

test("without an example report there is no question box to start with", async () => {
  serve();
  answers["/api/documents"] = () => json([]);
  await open();
  expect(headline()).not.toBeNull();
  expect(screen.queryByRole("textbox")).toBeNull();
});

test("no sample is offered while an answer runs, which would lose its place", async () => {
  serve();
  await open();
  await pick(0);
  answers["/api/questions"] = () => new Promise(() => {});
  fireEvent.click(button("Ask it live"));
  await wait();
  button("Stop");
  expect(screen.queryByRole("list", { name: "Sample questions" })).toBeNull();
});

test("a tab that is hidden or has its server doesn't ask for it", async () => {
  await open();
  await wait(120_000);
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
  const { length } = calls;
  fireEvent(document, new Event("visibilitychange"));
  await wait();
  expect(calls).toHaveLength(length);
  hidden.mockReturnValue(false);
  serve();
  fireEvent(document, new Event("visibilitychange"));
  await wait();
  const before = calls.length;
  fireEvent(document, new Event("visibilitychange"));
  await wait();
  expect(calls).toHaveLength(before);
});

test("without any example report, no sample can be asked live", async () => {
  serve();
  answers["/api/documents"] = () => json([UPLOAD]);
  await open();
  answers["/api/questions"] = () => json({ detail: "Daily limit." }, 429);
  await put("Capex?");
  await pick(TESLA);
  expect(button("Ask it live").ariaDisabled).toBe("true");
});
