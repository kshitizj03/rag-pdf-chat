import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";
import type { AnswerEvent, Citation } from "./answer";
import * as api from "./api";
import { screenSize } from "./test-setup";

vi.mock("./api", async (original) => ({
  ...(await original<typeof api>()),
  listDocuments: vi.fn(),
  ask: vi.fn(),
  pageImage: vi.fn(),
  boxes: vi.fn(),
}));
const pageImage = vi.mocked(api.pageImage);
const boxes = vi.mocked(api.boxes);

const FIRST: Citation = {
  number: 1,
  document_id: "d1",
  filename: "a.pdf",
  page: 39,
  pieces: ["Net sales", "$ 32,765"],
  found: true,
};
const SECOND: Citation = { ...FIRST, number: 2, page: 60, pieces: ["Total debt"] };
const LOST: Citation = { ...FIRST, number: 3, pieces: ["made up"], found: false };
const EVENTS: AnswerEvent[] = [
  { type: "token", text: "Text" },
  { type: "citation", ...FIRST },
  { type: "citation", ...SECOND },
  { type: "citation", ...LOST },
  { type: "sentence", no_source: false, numbers: [] },
  { type: "done", declined: false, ms: { first_token: 1, total: 2 } },
];

let revoke: ReturnType<typeof vi.fn>;

beforeEach(async () => {
  revoke = vi.spyOn(URL, "revokeObjectURL").mockReturnValue();
  pageImage.mockReset().mockImplementation(async (_, page) => `blob:${page}`);
  boxes.mockReset().mockResolvedValue([
    [0.1, 0.2, 0.3, 0.25],
    [0.8, 0.2, 0.9, 0.25],
  ]);
  vi.mocked(api.listDocuments).mockResolvedValue([
    {
      id: "d1",
      filename: "a.pdf",
      size_bytes: 1,
      page_count: 100,
      pages_done: 100,
      status: "ready",
      error: null,
      shared: false,
      delete_after: null,
    },
  ]);
  vi.mocked(api.ask).mockImplementation(async function* () {
    yield* EVENTS;
  });
});

afterEach(() => {
  screenSize.wide = true;
});

async function start() {
  render(<App />);
  await act(async () => {});
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "Q" } });
  fireEvent.click(screen.getByRole("button", { name: "Ask" }));
  await act(async () => {});
}

const citation = (number: number) =>
  screen.getByRole("button", { name: new RegExp(`^Source ${number},`) });

async function click(number: number) {
  citation(number).focus();
  fireEvent.click(citation(number));
  await act(async () => {});
}

const image = () => screen.queryByRole("img");

test("highlights every piece at its place and scrolls to the first", async () => {
  const scroll = vi.spyOn(Element.prototype, "scrollIntoView");
  await start();
  scroll.mockClear();
  await click(1);
  expect(document.querySelector("mark")).toBeNull();
  fireEvent.load(image() as HTMLElement);
  const marks = [...document.querySelectorAll("mark")];
  expect(marks.map(({ style }) => [style.left, style.top, style.width, style.height])).toEqual([
    ["10%", "20%", "20%", "5%"],
    ["80%", "20%", "10%", "5%"],
  ]);
  expect(scroll).toHaveBeenCalledOnce();
  expect(scroll.mock.contexts[0]).toBe(marks[0]);
  screen.getByText("Net sales ... $ 32,765");
});

test("words that can't be located leave the page with the quote beside it", async () => {
  boxes.mockResolvedValue([]);
  await start();
  await click(1);
  expect(image()).not.toBeNull();
  screen.getByText("Net sales ... $ 32,765");
  screen.getByText("These words couldn't be located on the image of this page.");
});

test("the page still opens if asking for the places fails", async () => {
  boxes.mockRejectedValue(new api.ApiError(503, "Busy."));
  await start();
  await click(1);
  expect(image()).not.toBeNull();
  screen.getByText("These words couldn't be located on the image of this page.");
});

test("a page that is gone keeps the quote", async () => {
  pageImage.mockRejectedValue(new api.ApiError(404, "No such page."));
  await start();
  await click(1);
  screen.getByText("This page is no longer available.");
  screen.getByText("Net sales ... $ 32,765");
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
});

test("a page that can't be shown right now can be asked for again", async () => {
  pageImage.mockRejectedValueOnce(new api.ApiError(503, "This page can't be shown right now."));
  await start();
  await click(1);
  screen.getByText("This page can't be shown right now.");
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await act(async () => {});
  expect(image()).not.toBeNull();
  expect(screen.queryByText("This page can't be shown right now.")).toBeNull();
});

test("an image that can't be decoded doesn't load forever", async () => {
  await start();
  await click(1);
  fireEvent.error(image() as HTMLElement);
  screen.getByText("This page can't be shown right now.");
  screen.getByRole("button", { name: "Try again" });
});

test("a quote that wasn't found opens the page, without looking for it again", async () => {
  await start();
  await click(3);
  expect(image()).not.toBeNull();
  expect(boxes).not.toHaveBeenCalled();
  screen.getByText("made up");
  screen.getByText("The passage on this page doesn't contain these words.");
});

test("a new click replaces the page, and a late reply to an earlier one is dropped", async () => {
  await start();
  let late = (_: string) => {};
  pageImage.mockReturnValueOnce(
    new Promise((resolve) => {
      late = resolve;
    }),
  );
  await click(1);
  await click(2);
  expect(image()?.getAttribute("src")).toBe("blob:60");
  await act(async () => late("blob:late"));
  expect(image()?.getAttribute("src")).toBe("blob:60");
  expect(revoke).toHaveBeenCalledExactlyOnceWith("blob:late");
  expect(citation(2).ariaCurrent).toBe("true");
  expect(citation(1).ariaCurrent).toBeNull();
  await click(1);
  expect(revoke).toHaveBeenLastCalledWith("blob:60");
});

test("on a wide screen Escape closes the source and leaves the focus in the chat", async () => {
  await start();
  await click(1);
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.activeElement).toBe(citation(1));
  fireEvent.keyDown(citation(1), { key: "Escape" });
  expect(image()).toBeNull();
  expect(revoke).toHaveBeenCalledExactlyOnceWith("blob:39");
  expect(document.activeElement).toBe(citation(1));
});

test("Close returns the focus to the citation", async () => {
  await start();
  await click(1);
  const close = screen.getByRole("button", { name: "Close" });
  close.focus();
  fireEvent.click(close);
  expect(image()).toBeNull();
  expect(document.activeElement).toBe(citation(1));
});

test("on a small screen the source is a dialog, and closing it returns the focus", async () => {
  screenSize.wide = false;
  await start();
  await click(1);
  const dialog = screen.getByRole<HTMLDialogElement>("dialog", { name: "Source" });
  (document.activeElement as HTMLElement).blur();
  // what the browser does on Escape
  act(() => dialog.close());
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.activeElement).toBe(citation(1));
});
