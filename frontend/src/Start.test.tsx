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
  id: "r1",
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

  serve(
    ["token", { text: "Live words." }],
    ["sentence", { no_source: false, numbers: [] }],
    ["done", { declined: false, ms: { first_token: 1, total: 2 } }],
  );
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
  recorded.getByText("Recorded answer");
  answered.getByText("Live words.");
  expect(answered.queryByText("Recorded answer")).toBeNull();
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
