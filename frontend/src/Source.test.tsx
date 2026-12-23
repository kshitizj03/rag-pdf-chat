import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";
import type { AnswerEvent, Citation } from "./answer";
import * as api from "./api";
import { screenSize } from "./test-setup";

vi.mock("./api", async (original) => ({
  ...(await original<typeof api>()),
  isAwake: async () => true,
  listDocuments: vi.fn(),
  uploadDocument: vi.fn(),
  deleteDocument: vi.fn(),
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
  passage: 0,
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
  vi.mocked(api.deleteDocument).mockReset().mockResolvedValue();
  vi.mocked(api.ask).mockImplementation(async function* () {
    yield* EVENTS;
    await new Promise(() => {}); // at its end, the answer would open a source by itself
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

test("words without a certain place leave the page with the quote beside it", async () => {
  boxes.mockResolvedValue([]);
  await start();
  await click(1);
  expect(image()).not.toBeNull();
  screen.getByText("Net sales ... $ 32,765");
  screen.getByText("The exact place of these words on this page couldn't be found.");
});

test("the page still opens if asking for the places fails, and they can be asked for again", async () => {
  boxes.mockRejectedValueOnce(new api.ApiError(503, "Busy."));
  await start();
  await click(1);
  expect(image()).not.toBeNull();
  screen.getByText("The highlights couldn't be loaded.");
  expect(screen.queryByText(/couldn't be found/)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await act(async () => {});
  fireEvent.load(image() as HTMLElement);
  expect(document.querySelectorAll("mark")).toHaveLength(2);
  expect(screen.queryByText("The highlights couldn't be loaded.")).toBeNull();
});

test("a page kept by the browser goes when its document is gone", async () => {
  let answer = (_: Error) => {};
  boxes.mockReturnValue(
    new Promise((_, reject) => {
      answer = reject;
    }),
  );
  await start();
  await click(1);
  fireEvent.load(image() as HTMLElement);
  await act(async () => answer(new api.ApiError(404, "No such page.")));
  expect(image()).toBeNull();
  screen.getByText("This page is no longer available.");
  screen.getByText("Net sales ... $ 32,765");
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
});

test("an image that comes after its document was found to be gone isn't shown", async () => {
  let late = (_: string) => {};
  pageImage.mockReturnValue(
    new Promise((resolve) => {
      late = resolve;
    }),
  );
  boxes.mockRejectedValue(new api.ApiError(404, "No such page."));
  await start();
  await click(1);
  await act(async () => late("blob:late"));
  expect(image()).toBeNull();
  expect(screen.queryByRole("button", { name: "Enlarge" })).toBeNull();
  expect(revoke).toHaveBeenCalledExactlyOnceWith("blob:late");
});

test("requests of a citation that is replaced or closed are aborted", async () => {
  await start();
  await click(1);
  const signals = () => [
    ...pageImage.mock.calls.map(([, , init]) => init?.signal?.aborted),
    ...boxes.mock.calls.map(([, , , , signal]) => signal?.aborted),
  ];
  expect(signals()).toEqual([false, false]);
  await click(2);
  expect(signals()).toEqual([true, false, true, false]);
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(signals()).toEqual([true, true, true, true]);
});

test("the whole file name can be seen", async () => {
  await start();
  await click(1);
  const panel = screen.getByRole("complementary", { name: "Source" });
  expect(within(panel).getByRole("heading", { name: "Page 39, a.pdf" }).title).toBe("a.pdf");
});

test("the highlighted words are announced beside the chat, and a dialog doesn't repeat them", async () => {
  await start();
  await click(1);
  fireEvent.load(image() as HTMLElement);
  screen.getByText("Highlighted on the page: Net sales ... $ 32,765");
  cleanup();
  screenSize.wide = false;
  await start();
  await click(1);
  fireEvent.load(image() as HTMLElement);
  screen.getByText("These words are highlighted on the page.");
});

test("an error about a file is shown in the chat or the dialog, and announced once", async () => {
  screenSize.wide = false;
  await start();
  const files = [new File(["PK"], "a.zip")];
  const drop = () => fireEvent.drop(document.body, { dataTransfer: { files, types: ["Files"] } });
  // every alert put into the page is announced
  const alerts = new Set<Element>();
  const observer = new MutationObserver(() => {
    for (const alert of document.querySelectorAll("[role=alert]")) alerts.add(alert);
  });
  observer.observe(document.body, { childList: true, subtree: true });

  drop();
  await within(screen.getByRole("main")).findByRole("alert");
  await click(1);
  const dialog = screen.getByRole<HTMLDialogElement>("dialog", { name: "Source" });
  expect(alerts.size).toBe(1);
  drop();
  await within(dialog).findByText("This file is not a PDF.");
  expect(alerts.size).toBe(2);
  act(() => dialog.close());
  await act(async () => {});
  expect(alerts.size).toBe(2);
  observer.disconnect();
});

test("a list that can't be loaded stays visible in the dialog, but is announced once", async () => {
  screenSize.wide = false;
  await start();
  vi.mocked(api.listDocuments).mockRejectedValue(new api.ApiError(0, "No connection."));
  const files = [new File(["%PDF"], "b.pdf")];
  vi.mocked(api.uploadDocument).mockRejectedValue(new api.ApiError(0, ""));
  fireEvent.drop(document.body, { dataTransfer: { files, types: ["Files"] } });
  const alert = await within(screen.getByRole("main")).findByRole("alert");
  expect(alert.textContent).toContain("No connection.");
  await click(1);
  const dialog = screen.getByRole<HTMLDialogElement>("dialog", { name: "Source" });
  within(dialog).getByText(/No connection\./);
  expect(screen.queryByRole("alert")).toBeNull();
  act(() => dialog.close());
  within(screen.getByRole("main")).getByText(/No connection\./);
  expect(screen.queryByRole("alert")).toBeNull();

  // after a success, the next failure is news again
  vi.mocked(api.listDocuments).mockResolvedValueOnce([]);
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await act(async () => {});
  expect(screen.queryByText(/No connection\./)).toBeNull();
  fireEvent.drop(document.body, { dataTransfer: { files, types: ["Files"] } });
  await within(screen.getByRole("main")).findByRole("alert");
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
  screen.getByRole("button", { name: "Try again" }).focus();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await act(async () => {});
  expect(image()).not.toBeNull();
  expect(screen.queryByText("This page can't be shown right now.")).toBeNull();
  // the button is gone, and Escape has to work still
  expect(document.activeElement).toBe(screen.getByRole("button", { name: "Close" }));
  fireEvent.keyDown(document.activeElement as HTMLElement, { key: "Escape" });
  expect(image()).toBeNull();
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
  await click(1);
  expect(pageImage.mock.lastCall?.[2]?.cache).not.toBe("no-cache");
  boxes.mockClear();
  await click(3);
  // nothing else would notice that the document is gone
  expect(pageImage.mock.lastCall?.[2]?.cache).toBe("no-cache");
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

test("closes the source when its document is deleted", async () => {
  vi.spyOn(window, "confirm").mockReturnValue(true);
  await start();
  await click(1);
  expect(image()).not.toBeNull();
  vi.mocked(api.listDocuments).mockResolvedValue([]);
  fireEvent.click(screen.getByRole("button", { name: "Delete a.pdf", hidden: true }));
  await act(async () => {});
  expect(image()).toBeNull();
  expect(screen.queryByRole("heading", { name: /^Page 39/ })).toBeNull();
  expect(revoke).toHaveBeenCalledWith("blob:39");
});

test("says how long to wait when the page limit is reached", async () => {
  const refusal = "You have reached your daily limit. Try again tomorrow.";
  pageImage.mockRejectedValue(new api.ApiError(429, refusal));
  await start();
  await click(1);
  screen.getByText(refusal);
  // asking again today can't work
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
});

test("closes the source of a document that another tab has deleted", async () => {
  vi.spyOn(window, "confirm").mockReturnValue(true);
  await start();
  await click(1);
  vi.mocked(api.deleteDocument).mockRejectedValueOnce(new api.ApiError(404, "No such document."));
  fireEvent.click(screen.getByRole("button", { name: "Delete a.pdf", hidden: true }));
  await act(async () => {});
  expect(image()).toBeNull();
  screen.getByText("No such document.");
});
