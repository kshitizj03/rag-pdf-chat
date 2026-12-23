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
  filename: "NIKE_2021_10K.pdf",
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

const LIVE: [string, object][] = [
  ["token", { text: "Live words." }],
  ["sentence", { no_source: false, numbers: [] }],
  ["done", { declined: false, ms: { first_token: 1, total: 2 } }],
];
const FIRST = firstFound(playSample(SAMPLES[0]));
const NIKE = "Nike annual report 2021";
/** In the closed drawer. */
const tick = (name: string) => screen.getByRole("checkbox", { name, hidden: true });

async function newChat() {
  fireEvent.click(button("New chat"));
  await wait();
}

test("the recorded samples are complete", () => {
  const pages = Object.keys(import.meta.glob("../public/samples/*.png"));
  expect(SAMPLES).toHaveLength(3);
  for (const sample of SAMPLES) {
    expect(playSample(sample).state).toBe("done");
    expect(firstFound(playSample(sample))).toBeDefined(); // a sample opens a page
    for (const event of sample.events) {
      if (event.type !== "citation") continue;
      expect(event.found).toBe(true);
      expect(event.recorded?.boxes.length).toBeGreaterThan(0);
      expect(pages).toContain(`../public${event.recorded?.image}`);
    }
  }
});

test("a sample question shows its recorded answer without the API", async () => {
  await open();
  await pick(0);
  expect(headline()).toBeNull();
  const answer = within(screen.getByRole("article"));
  answer.getByText("Recorded answer.");
  answer.getByText(/^Recorded on \d+ \w+ \d{4} with ./);
  const heading = answer.getByRole("heading", {
    name: SAMPLES[0].question,
    description: "Recorded answer.",
  });
  expect(document.activeElement).toBe(heading);

  const image = screen.getByRole("img", { name: `Page ${FIRST?.page} of ${NIKE}` });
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
  fireEvent.click(button(/^Source 1,/)); // opened by the reader
  await newChat();
  expect(screen.queryByRole("complementary", { name: "Source" })).toBeNull();
  await pick(1);
  const page = firstFound(playSample(SAMPLES[1]))?.page;
  source().getByRole("heading", { name: new RegExp(`^Page ${page},`) });
});

test("the second click of a double click does nothing", async () => {
  serve();
  await open();
  await pick(0);
  fireEvent.click(button("Ask it live"), { detail: 2 });
  await wait();
  expect(asked()).toEqual([]);
  expect(screen.getAllByRole("article")).toHaveLength(1);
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
  expect(reason()?.textContent).toBe("as soon as the server has started.");
  fireEvent.click(live());
  await wait();
  expect(calls.some(({ path }) => path !== "/api/health")).toBe(false);

  serve(...LIVE);
  await wait(10_000);
  expect(live().ariaDisabled).toBe("false");
  expect(reason()?.textContent).toBe("");
  fireEvent.click(live());
  await wait();
  // without the recorded answer as history: the question makes sense alone
  expect(asked()).toEqual([
    { question: SAMPLES[0].question, history: [], document_ids: [REPORT.id] },
  ]);
  const [recorded, answered] = screen.getAllByRole("article").map((article) => within(article));
  recorded.getByText("Recorded answer.");
  answered.getByText("Live words.");
  expect(answered.queryByText("Recorded answer.")).toBeNull();

  // in the history once, as it was answered live
  await put("And in 2017?");
  expect(asked().at(-1).history).toEqual([
    { question: SAMPLES[0].question, answer: "Live words." },
  ]);
});

test("a follow-up to a recorded answer sends it along", async () => {
  serve();
  await open();
  await pick(0);
  await put("And in 2020?");
  expect(asked()[0].history).toEqual([
    { question: SAMPLES[0].question, answer: expect.stringMatching(/73,300 employees/) },
  ]);
});

test("a sample can be asked live if its own reports are there", async () => {
  serve(...LIVE);
  await open();
  await pick(0);
  expect(button("Ask it live").ariaDisabled).toBe("false");
  await newChat();
  await pick(1);
  expect(button("Ask it live").ariaDisabled).toBe("true");
  screen.getByText("a report it needs isn't available right now.");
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
  tick(NIKE);
});

test("a browser without the newest functions finds the server too", async () => {
  vi.stubGlobal("AbortSignal", { prototype: AbortSignal.prototype });
  serve();
  await open();
  await pick(0);
  tick(NIKE);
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

test("a live question that is refused isn't put in the box", async () => {
  serve();
  await open();
  await pick(0);
  answers["/api/questions"] = () => json({ detail: "Daily limit." }, 429);
  fireEvent.click(button("Ask it live"));
  await wait();
  expect(screen.getByRole("alert").textContent).toBe("Daily limit.");
  expect(screen.getByRole<HTMLTextAreaElement>("textbox").value).toBe("");
});

test("the start screen stays although example reports exist, until the first upload", async () => {
  serve();
  await open();
  expect(headline()).not.toBeNull();
  expect(screen.queryByRole("checkbox")).toBeNull();
  answers["/api/documents"] = () =>
    json(calls.at(-1)?.method === "POST" ? UPLOAD : [UPLOAD, REPORT]);
  const input = document.querySelector("input[type=file]") as HTMLInputElement;
  fireEvent.change(input, { target: { files: [new File(["%PDF-1.7"], "mine.pdf")] } });
  await wait();
  expect(headline()).toBeNull();
  tick("mine.pdf");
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
  tick(NIKE);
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
  screen.getByRole("textbox", { name: "Your question" });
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
    name: `Page ${FIRST?.page}, ${NIKE}`,
  });
});

test("a refused question from the start screen stays in the box", async () => {
  serve();
  answers["/api/questions"] = () => json({ detail: "Daily limit." }, 429);
  await open();
  await put("Capex?");
  expect(screen.getByRole("alert").textContent).toBe("Daily limit.");
  expect(box().value).toBe("Capex?");
});

test("while the server starts, a question can be typed but not asked", async () => {
  await open();
  await wait(2000);
  screen.getByRole("textbox", {
    name: "Your question",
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
  answers["/api/documents"] = () => json([]);
  await open();
  answers["/api/questions"] = () => json({ detail: "Daily limit." }, 429);
  await pick(0);
  expect(button("Ask it live").ariaDisabled).toBe("true");
});

test("a new chat goes back to the start screen, with nothing left of the old one", async () => {
  serve(...LIVE);
  await open();
  await pick(0);
  let finish = (_: Response) => {};
  const answer = answers["/api/questions"];
  answers["/api/questions"] = () =>
    new Promise((resolve) => {
      finish = resolve;
    });
  fireEvent.click(button("Ask it live"));
  await wait();
  button("New chat").focus();
  await newChat();
  expect(headline()).not.toBeNull();
  expect(document.activeElement).toBe(main());
  expect(screen.queryByRole("article")).toBeNull();
  await act(async () => finish(await answer())); // the old answer comes too late
  expect(headline()).not.toBeNull();

  answers["/api/questions"] = answer;
  await put("What did Nike sell?");
  expect(asked().at(-1).history).toEqual([]);
  expect(screen.getAllByRole("article")).toHaveLength(1);
});

test("with an own document, a new chat is an empty one", async () => {
  serve(...LIVE);
  answers["/api/documents"] = () => json([UPLOAD, REPORT]);
  await open();
  await put("Capex?");
  expect(asked()[0].document_ids).toEqual([UPLOAD.id]);
  await newChat();
  expect(headline()).toBeNull();
  expect(screen.queryByRole("article")).toBeNull();
  within(main()).getByText(/^Ask about mine\.pdf\./);
});
