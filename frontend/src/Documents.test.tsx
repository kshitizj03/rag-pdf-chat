import { act, configure, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";
import * as api from "./api";

vi.mock("./api", async (original) => ({
  ...(await original<typeof api>()),
  isAwake: async () => true,
  listDocuments: vi.fn(),
  uploadDocument: vi.fn(),
  deleteDocument: vi.fn(),
}));
configure({ defaultHidden: true }); // most of it is in the closed drawer

const listDocuments = vi.mocked(api.listDocuments);
const uploadDocument = vi.mocked(api.uploadDocument);
const deleteDocument = vi.mocked(api.deleteDocument);

const READY: api.Document = {
  id: "ready",
  filename: "3M 2018 10-K.pdf",
  size_bytes: 1000,
  page_count: 160,
  pages_done: 160,
  status: "ready",
  error: null,
  shared: false,
  delete_after: null,
};
const PROCESSING: api.Document = {
  ...READY,
  id: "processing",
  filename: "my-report.pdf",
  page_count: 120,
  pages_done: 41,
  status: "processing",
};
const pdf = (content = "%PDF-1.7", name = "report.pdf") => new File([content], name);

let hidden: boolean;

beforeEach(() => {
  vi.useFakeTimers();
  hidden = false;
  vi.spyOn(document, "hidden", "get").mockImplementation(() => hidden);
  vi.spyOn(window, "confirm").mockReturnValue(true);
  listDocuments.mockReset().mockResolvedValue([]);
  uploadDocument.mockReset().mockResolvedValue(PROCESSING);
  deleteDocument.mockReset().mockResolvedValue();
});

afterEach(() => {
  vi.useRealTimers();
});

const wait = (ms = 0) => act(() => vi.advanceTimersByTimeAsync(ms));

async function open(...documents: api.Document[]) {
  listDocuments.mockResolvedValue(documents);
  render(<App />);
  await wait();
  listDocuments.mockClear();
}

const tick = (name: string) => screen.getByRole<HTMLInputElement>("checkbox", { name });
const button = (name: string) => screen.getByRole("button", { name });
const announced = () => screen.getByRole("status").textContent;
const never = new Promise<never>(() => {});

async function choose(file: File) {
  const input = document.querySelector("input[type=file]") as HTMLInputElement;
  fireEvent.change(input, { target: { files: [file] } });
  await wait();
}

async function drop(...files: File[]) {
  fireEvent.drop(document.body, { dataTransfer: { files, types: ["Files"] } });
  await wait();
}

test("shows progress, a failed document's reason, and the size of a ready one", async () => {
  await open(READY, PROCESSING, {
    ...READY,
    id: "failed",
    filename: "locked.pdf",
    status: "failed",
    error: "This PDF is password-protected.",
  });
  screen.getByText("page 41 of 120");
  screen.getByText("This PDF is password-protected.");
  screen.getByText("160 pages");
});

test("a waiting document, also before its pages are counted", async () => {
  await open(
    { ...PROCESSING, status: "queued", page_count: null, pages_done: 0 },
    { ...PROCESSING, id: "started", page_count: null, pages_done: 0 },
  );
  screen.getByText("waiting to be read");
  screen.getByText("reading");
});

test("the notice belongs to the upload button", async () => {
  await open();
  const notice = document.getElementById(
    button("Upload a PDF").getAttribute("aria-describedby") ?? "",
  );
  expect(notice?.textContent).toMatch(/public documents only/);
  expect(notice?.textContent).toMatch(/sent to Cloudflare/);
  expect(notice?.textContent).toMatch(
    /can't be opened after 24 hours and are deleted the next time the server runs/,
  );
  expect(notice?.textContent).toMatch(/keep page images for up to a day/);
  expect(notice?.textContent).toMatch(/20 MB/);
});

test("ready documents are ticked at first, others can't be", async () => {
  await open(READY, PROCESSING);
  expect(tick(READY.filename).checked).toBe(true);
  expect(tick(PROCESSING.filename).checked).toBe(false);
  fireEvent.click(tick(PROCESSING.filename));
  expect(tick(PROCESSING.filename).checked).toBe(false);
  fireEvent.click(tick(READY.filename));
  expect(tick(READY.filename).checked).toBe(false);
});

test("announcements aren't silenced by a closed drawer", async () => {
  await open(READY);
  expect(document.getElementById("documents-panel")?.contains(screen.getByRole("status"))).toBe(
    false,
  );
});

const chat = () => within(screen.getByRole("main"));
const drawer = () => document.getElementById("documents-panel") as HTMLElement;
const showDrawer = () =>
  fireEvent(drawer(), Object.assign(new Event("toggle"), { newState: "open" }));

test("with the drawer closed, the chat shows an upload, its reading and how it ends", async () => {
  await open(READY);
  let finish = (_: api.Document) => {};
  uploadDocument.mockReturnValue(
    new Promise((resolve) => {
      finish = resolve;
    }),
  );
  await drop(pdf());
  chat().getByText("Uploading report.pdf");
  listDocuments.mockResolvedValue([READY, PROCESSING]);
  await act(async () => finish(PROCESSING));
  expect(chat().queryByText(/Uploading/)).toBeNull();
  chat().getByText("my-report.pdf: page 41 of 120");
  listDocuments.mockResolvedValue([READY, { ...PROCESSING, status: "failed", error: "No text." }]);
  await wait(2000);
  chat().getByText("my-report.pdf failed: No text.");
  expect(chat().queryByText(/page 41/)).toBeNull();
});

test("the progress of the only document isn't shown twice", async () => {
  await open(PROCESSING);
  expect(chat().getAllByText(/page 41 of 120/)).toHaveLength(1);
});

test("with the drawer closed, the chat shows what went wrong", async () => {
  await open(READY, PROCESSING);
  await drop(pdf("PK"));
  expect(chat().getByRole("alert").textContent).toBe("This file is not a PDF.");
  await drop(pdf(`%PDF${"x".repeat(20 * 1024 * 1024)}`));
  expect(chat().getByRole("alert").textContent).toBe("The file is larger than 20 MB.");
  uploadDocument.mockRejectedValueOnce(new api.ApiError(429, "You have reached your daily limit."));
  await drop(pdf());
  expect(chat().getByRole("alert").textContent).toBe("You have reached your daily limit.");
  expect(chat().queryByText(/Uploading/)).toBeNull();

  // seen in the drawer, it doesn't come back
  showDrawer();
  expect(chat().queryByRole("alert")).toBeNull();
  expect(drawer().textContent).toContain("You have reached your daily limit.");
  act(() => drawer().hidePopover());
  expect(chat().queryByRole("alert")).toBeNull();

  listDocuments.mockRejectedValueOnce(new api.ApiError(0, "The server can't be reached."));
  await wait(2000);
  expect(chat().getByRole("alert").textContent).toContain("The server can't be reached.");
  fireEvent.click(chat().getByRole("button", { name: "Try again" }));
  await wait();
  expect(chat().queryByRole("alert")).toBeNull();
});

test("the drawer closes when the focus leaves it, but not for its own button", async () => {
  await open(READY);
  const hide = vi.spyOn(HTMLElement.prototype, "hidePopover");
  const box = drawer().querySelector("input[type=checkbox]") as HTMLElement;
  const leave = (relatedTarget: Element | null) => fireEvent.blur(box, { relatedTarget });
  leave(screen.getByRole("textbox"));
  expect(hide).not.toHaveBeenCalled(); // it is closed
  showDrawer();
  leave(drawer().querySelector("button")); // to another control in it
  leave(null); // to another window, such as the file picker
  leave(button("Documents")); // whose click closes it
  expect(hide).not.toHaveBeenCalled();
  leave(screen.getByRole("textbox"));
  expect(hide).toHaveBeenCalledOnce();
});

test("a document that becomes ready is ticked, and an unticked one stays unticked", async () => {
  await open(READY, PROCESSING);
  fireEvent.click(tick(READY.filename));
  fireEvent.click(tick(PROCESSING.filename)); // does nothing yet
  listDocuments.mockResolvedValue([READY, { ...PROCESSING, status: "ready" }]);
  await wait(2000);
  expect(tick(PROCESSING.filename).checked).toBe(true);
  expect(tick(READY.filename).checked).toBe(false);
});

test("asks every 2 seconds until nothing is being processed", async () => {
  await open(PROCESSING);
  await wait(1999);
  expect(listDocuments).toHaveBeenCalledTimes(0);
  await wait(1);
  expect(listDocuments).toHaveBeenCalledTimes(1);
  listDocuments.mockResolvedValue([{ ...PROCESSING, status: "ready" }]);
  await wait(2000);
  expect(listDocuments).toHaveBeenCalledTimes(2);
  await wait(10_000);
  expect(listDocuments).toHaveBeenCalledTimes(2);
});

test("doesn't ask while the tab is hidden", async () => {
  await open(PROCESSING);
  hidden = true;
  await wait(10_000);
  expect(listDocuments).not.toHaveBeenCalled();
  hidden = false;
  await wait(2000);
  expect(listDocuments).toHaveBeenCalledTimes(1);
});

test("waits for a slow answer before asking again", async () => {
  await open(PROCESSING);
  listDocuments.mockReturnValue(new Promise(() => {}));
  await wait(20_000);
  expect(listDocuments).toHaveBeenCalledTimes(1);
});

test("a failed poll keeps the list and tries again", async () => {
  await open(PROCESSING);
  listDocuments.mockRejectedValueOnce(new api.ApiError(0, "The server can't be reached."));
  await wait(2000);
  expect(screen.getByRole("alert").textContent).toContain("The server can't be reached.");
  screen.getByText("page 41 of 120");
  await wait(2000);
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a list that can't be loaded can be asked for again", async () => {
  listDocuments.mockRejectedValue(new api.ApiError(500, "Something went wrong.", "r1"));
  render(<App />);
  await wait();
  expect(screen.getByRole("alert").textContent).toContain("Something went wrong. (Request r1)");
  listDocuments.mockResolvedValue([READY]);
  fireEvent.click(button("Try again"));
  await wait();
  tick(READY.filename);
  expect(screen.queryByRole("alert")).toBeNull();
});

test("uploads a chosen file and shows it", async () => {
  await open();
  let finish = (_: api.Document) => {};
  uploadDocument.mockReturnValue(
    new Promise((resolve) => {
      finish = resolve;
    }),
  );
  const file = pdf();
  await choose(file);
  expect(uploadDocument).toHaveBeenCalledExactlyOnceWith(file);
  expect(announced()).toBe("Uploading report.pdf");
  expect(button("Upload a PDF").ariaDisabled).toBe("true");
  listDocuments.mockResolvedValue([PROCESSING]);
  await act(async () => finish(PROCESSING));
  screen.getByText("page 41 of 120");
  expect(button("Upload a PDF").ariaDisabled).toBe("false");
});

test("the upload button keeps the focus during an upload, and then does nothing", async () => {
  await open();
  uploadDocument.mockReturnValue(never);
  const picker = vi.spyOn(HTMLInputElement.prototype, "click").mockReturnValue();
  button("Upload a PDF").focus();
  await choose(pdf());
  expect(document.activeElement).toBe(button("Upload a PDF"));
  fireEvent.click(button("Upload a PDF"));
  expect(picker).not.toHaveBeenCalled();
});

test("the progress can be reached with the keyboard", async () => {
  await open(PROCESSING);
  const box = screen.getByRole("checkbox", { description: "page 41 of 120" });
  box.focus();
  expect(document.activeElement).toBe(box);
  expect(box.ariaDisabled).toBe("true");
});

test("announces a document that becomes ready or fails, but no pages", async () => {
  const other = { ...PROCESSING, id: "other", filename: "other.pdf" };
  await open(READY, PROCESSING, other);
  expect(announced()).toBe("");
  listDocuments.mockResolvedValue([READY, { ...PROCESSING, pages_done: 51 }, other]);
  await wait(2000);
  screen.getByText("page 51 of 120");
  expect(announced()).toBe("");
  listDocuments.mockResolvedValue([READY, { ...PROCESSING, status: "ready" }, other]);
  await wait(2000);
  expect(announced()).toBe("my-report.pdf is ready.");
  listDocuments.mockResolvedValue([
    READY,
    { ...PROCESSING, status: "ready" },
    { ...other, status: "failed", error: "This PDF has no text." },
  ]);
  await wait(2000);
  expect(announced()).toBe("other.pdf failed: This PDF has no text.");
});

test("an uploaded document is shown at once, and only once", async () => {
  await open(PROCESSING);
  listDocuments.mockReturnValue(never);
  uploadDocument.mockResolvedValue({ ...PROCESSING, id: "new", filename: "new.pdf" });
  await choose(pdf());
  tick("new.pdf");
  uploadDocument.mockResolvedValue({ ...PROCESSING, id: "new", filename: "new.pdf" });
  await choose(pdf());
  expect(screen.getAllByRole("checkbox")).toHaveLength(2);
});

test("a file dropped during another upload is refused with a message", async () => {
  await open();
  let finish = (_: api.Document) => {};
  uploadDocument.mockReturnValue(
    new Promise((resolve) => {
      finish = resolve;
    }),
  );
  await choose(pdf());
  await drop(pdf());
  expect(uploadDocument).toHaveBeenCalledOnce();
  expect(screen.getByRole("alert").textContent).toBe(
    "Wait until the last upload or deletion is finished.",
  );
  await act(async () => finish(PROCESSING));
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a list asked for before an upload doesn't hide it", async () => {
  await open(PROCESSING);
  let late = (_: api.Document[]) => {};
  listDocuments.mockReturnValueOnce(
    new Promise((resolve) => {
      late = resolve;
    }),
  );
  await wait(2000);
  listDocuments.mockResolvedValue([PROCESSING, { ...PROCESSING, id: "new", filename: "new.pdf" }]);
  await choose(pdf());
  await act(async () => late([PROCESSING]));
  tick("new.pdf");
});

test("uploads a file dropped anywhere on the page", async () => {
  await open();
  await drop(pdf());
  expect(uploadDocument).toHaveBeenCalledOnce();
});

test("the browser doesn't open a dropped file, and dragged text is left alone", async () => {
  await open();
  const notPrevented = (types: string[]) =>
    fireEvent.dragOver(document.body, { dataTransfer: { types } });
  expect(notPrevented(["Files"])).toBe(false);
  expect(notPrevented(["text/plain"])).toBe(true);
});

test("refuses files that can't be uploaded before sending them", async () => {
  await open();
  await choose(pdf("PK", "report.pdf"));
  expect(screen.getByRole("alert").textContent).toBe("This file is not a PDF.");
  await choose(pdf(`%PDF${"x".repeat(20 * 1024 * 1024)}`));
  expect(screen.getByRole("alert").textContent).toBe("The file is larger than 20 MB.");
  await drop(pdf(), pdf());
  expect(screen.getByRole("alert").textContent).toBe("Drop one PDF at a time.");
  expect(uploadDocument).not.toHaveBeenCalled();
  await choose(pdf());
  expect(uploadDocument).toHaveBeenCalledOnce();
  expect(screen.queryByRole("alert")).toBeNull();
});

test("shows why the server refused an upload", async () => {
  await open();
  uploadDocument.mockRejectedValue(new api.ApiError(429, "You have reached your daily limit."));
  await choose(pdf());
  expect(screen.getByRole("alert").textContent).toBe("You have reached your daily limit.");
  expect(button("Upload a PDF").ariaDisabled).toBe("false");
});

test("deletes after a confirmation", async () => {
  await open(READY);
  vi.mocked(window.confirm).mockReturnValue(false);
  fireEvent.click(button(`Delete ${READY.filename}`));
  await wait();
  expect(deleteDocument).not.toHaveBeenCalled();
  vi.mocked(window.confirm).mockReturnValue(true);
  listDocuments.mockResolvedValue([]);
  fireEvent.click(button(`Delete ${READY.filename}`));
  await wait();
  expect(deleteDocument).toHaveBeenCalledExactlyOnceWith("ready");
  expect(screen.queryByText(READY.filename)).toBeNull();
});

test("a deleted document disappears at once, and the focus goes to the heading", async () => {
  await open(READY, PROCESSING);
  listDocuments.mockReturnValue(never);
  button(`Delete ${READY.filename}`).focus();
  fireEvent.click(button(`Delete ${READY.filename}`));
  await wait();
  expect(screen.queryByText(READY.filename)).toBeNull();
  expect(announced()).toBe(`Deleted ${READY.filename}`);
  expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Documents to search" }));
});

test("a deletion doesn't take the focus from somewhere else", async () => {
  await open(READY);
  let finish = () => {};
  deleteDocument.mockReturnValue(
    new Promise((resolve) => {
      finish = resolve;
    }),
  );
  button(`Delete ${READY.filename}`).focus();
  fireEvent.click(button(`Delete ${READY.filename}`));
  button("Upload a PDF").focus();
  listDocuments.mockResolvedValue([]);
  await act(async () => finish());
  expect(screen.queryByText(READY.filename)).toBeNull();
  expect(document.activeElement).toBe(button("Upload a PDF"));
});

test("shared documents can't be deleted", async () => {
  await open({ ...READY, shared: true });
  expect(screen.queryByRole("button", { name: /^Delete/ })).toBeNull();
});

test("a file name is shown as text", async () => {
  await open({ ...READY, filename: "<img src=x onerror=alert(1)>" });
  screen.getByText("<img src=x onerror=alert(1)>");
  expect(document.querySelector("img")).toBeNull();
});

const EXAMPLE: api.Document = {
  ...READY,
  id: "example",
  filename: "NIKE_2021_10K.pdf",
  shared: true,
};
const ticked = () =>
  screen
    .getAllByRole<HTMLInputElement>("checkbox")
    .filter(({ checked }) => checked)
    .map(({ ariaLabel }) => ariaLabel);

test("the list says whose the documents are, and calls the examples by a name", async () => {
  await open(EXAMPLE, READY);
  const names = (list: string) =>
    within(screen.getByRole("list", { name: list }))
      .getAllByRole("checkbox")
      .map(({ ariaLabel }) => ariaLabel);
  expect(names("Your documents, which only you can see")).toEqual([READY.filename]);
  expect(names("Example reports, for everyone to try")).toEqual(["Nike annual report 2021"]);
});

test("whoever has a document asks about that one, until it is gone or has failed", async () => {
  await open(EXAMPLE, PROCESSING);
  expect(ticked()).toEqual([]);
  screen.getByText("You can ask as soon as your document has been read.");
  listDocuments.mockResolvedValue([EXAMPLE, { ...PROCESSING, status: "ready" }]);
  await wait(2000);
  expect(ticked()).toEqual([PROCESSING.filename]);
  chat().getByText(/^Ask about my-report\.pdf\./);

  fireEvent.click(tick("Nike annual report 2021"));
  expect(ticked()).toHaveLength(2);
  fireEvent.click(tick("Nike annual report 2021"));
  fireEvent.click(tick(PROCESSING.filename));
  screen.getByText("Tick a document to search it.");

  listDocuments.mockResolvedValue([EXAMPLE]);
  fireEvent.click(button(`Delete ${PROCESSING.filename}`));
  await wait();
  expect(ticked()).toEqual(["Nike annual report 2021"]);
});

test("an upload that fails leaves the example reports to ask about", async () => {
  await open(EXAMPLE, PROCESSING);
  listDocuments.mockResolvedValue([
    EXAMPLE,
    { ...PROCESSING, status: "failed", error: "No text." },
  ]);
  await wait(2000);
  expect(ticked()).toEqual(["Nike annual report 2021"]);
});
