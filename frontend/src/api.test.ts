import { beforeEach, expect, test, vi } from "vitest";
import {
  ApiError,
  ask,
  boxes,
  deleteDocument,
  listDocuments,
  pageImage,
  uploadDocument,
} from "./api";

const API = "http://localhost:8000/api";
const json = (body: unknown, status = 200) => Response.json(body, { status });
const unauthorized = () => json({ detail: "Missing or unknown token.", request_id: "r" }, 401);

let calls: {
  method: string;
  url: string;
  token: string | null;
  body: unknown;
  init: RequestInit;
}[];

/** Answers POST /api/visitors with t1, t2, ... and everything else with `answer`. */
function serve(answer: (token: string | null, init: RequestInit) => Response | Promise<Response>) {
  let visitors = 0;
  vi.stubGlobal("fetch", async (url: string, init: RequestInit = {}) => {
    const token = new Headers(init.headers).get("authorization");
    calls.push({ method: init.method ?? "GET", url, token, body: init.body, init });
    return url === `${API}/visitors` ? json({ token: `t${++visitors}` }, 201) : answer(token, init);
  });
}

const visitorsMade = () => calls.filter(({ url }) => url === `${API}/visitors`).length;

beforeEach(() => {
  calls = [];
  localStorage.clear();
});

test("the first request gets a token, and the next ones use it", async () => {
  serve(() => json([]));
  await listDocuments();
  await listDocuments();
  expect(calls.map(({ method, url, token }) => [method, url, token])).toEqual([
    ["POST", `${API}/visitors`, null],
    ["GET", `${API}/documents`, "Bearer t1"],
    ["GET", `${API}/documents`, "Bearer t1"],
  ]);
});

test("requests at the same time share one new token", async () => {
  serve(() => json([]));
  await Promise.all([listDocuments(), listDocuments()]);
  expect(visitorsMade()).toBe(1);
});

test("an unknown token is replaced once and the request sent again", async () => {
  localStorage.setItem("visitor-token", "old");
  serve((token) => (token === "Bearer t1" ? json([]) : unauthorized()));
  await expect(Promise.all([listDocuments(), listDocuments()])).resolves.toEqual([[], []]);
  expect(visitorsMade()).toBe(1);
  expect(localStorage.getItem("visitor-token")).toBe("t1");
});

test("a late 401 for the old token uses the new one that is already there", async () => {
  localStorage.setItem("visitor-token", "old");
  serve((token) => {
    if (token === "Bearer newer") return json([]);
    localStorage.setItem("visitor-token", "newer");
    return unauthorized();
  });
  await listDocuments();
  expect(visitorsMade()).toBe(0);
});

test.each([
  ["reading and writing", ["getItem", "setItem"]],
  ["writing", ["setItem"]],
] as const)(
  "without %s of storage, one visitor lasts until the page is closed",
  async (_, blocked) => {
    localStorage.setItem("visitor-token", "old");
    for (const method of blocked) {
      vi.spyOn(Storage.prototype, method).mockImplementation(() => {
        throw new DOMException("Blocked.", "SecurityError");
      });
    }
    vi.resetModules(); // the token is kept in the module
    const fresh = await import("./api");
    serve((token) => (token === "Bearer t1" ? json([]) : unauthorized()));
    await fresh.listDocuments();
    await fresh.listDocuments();
    expect(visitorsMade()).toBe(1);
  },
);

test("a second 401 is an error, not a loop", async () => {
  localStorage.setItem("visitor-token", "old");
  serve(unauthorized);
  await expect(listDocuments()).rejects.toMatchObject({ status: 401 });
  expect(visitorsMade()).toBe(1);
  expect(calls).toHaveLength(3);
});

test("an error carries the server's words and request ID", async () => {
  serve(() => json({ detail: "You have reached your daily limit.", request_id: "r7" }, 429));
  const error = await listDocuments().catch((e) => e);
  expect(error).toBeInstanceOf(ApiError);
  expect(error).toMatchObject({
    status: 429,
    message: "You have reached your daily limit.",
    requestId: "r7",
  });
});

test("an error page that isn't ours has a plain message", async () => {
  serve(() => new Response("<h1>Bad gateway</h1>", { status: 502 }));
  await expect(listDocuments()).rejects.toMatchObject({
    status: 502,
    message: "Something went wrong. Try again in a moment.",
  });
});

test("no connection has a plain message", async () => {
  vi.stubGlobal("fetch", () => Promise.reject(new TypeError("Failed to fetch")));
  await expect(listDocuments()).rejects.toMatchObject({
    status: 0,
    message: "The server can't be reached. Try again in a moment.",
  });
});

test("upload sends the file in the field the server reads", async () => {
  serve(() => json({ id: "d1" }, 202));
  const file = new File(["%PDF-1.7"], "report.pdf");
  expect(await uploadDocument(file)).toEqual({ id: "d1" });
  expect(calls[1]).toMatchObject({ method: "POST", url: `${API}/documents` });
  expect((calls[1].body as FormData).get("file")).toMatchObject({ name: "report.pdf" });
});

test("delete accepts the empty answer", async () => {
  serve(() => new Response(null, { status: 204 }));
  await deleteDocument("d1");
  expect(calls[1]).toMatchObject({ method: "DELETE", url: `${API}/documents/d1` });
});

test("a page image becomes an object URL", async () => {
  URL.createObjectURL = vi.fn(() => "blob:page");
  serve(() => new Response("png"));
  const { signal } = new AbortController();
  expect(await pageImage("d1", 39, { signal, cache: "no-cache" })).toBe("blob:page");
  expect(calls[1]).toMatchObject({ url: `${API}/documents/d1/pages/39.png`, token: "Bearer t1" });
  expect(calls[1].init.signal).toBe(signal);
  expect(calls[1].init.cache).toBe("no-cache");
});

test("boxes are unpacked", async () => {
  serve(() => json({ boxes: [[0, 0, 0.5, 0.1]] }));
  const { signal } = new AbortController();
  expect(await boxes("d1", 39, 2, ["Total"], signal)).toEqual([[0, 0, 0.5, 0.1]]);
  expect(calls[1].init.signal).toBe(signal);
  expect(calls[1]).toMatchObject({
    method: "POST",
    url: `${API}/documents/d1/pages/39/boxes`,
    body: '{"passage":2,"pieces":["Total"]}',
  });
});

test("ask sends the question and yields the events", async () => {
  serve(() => new Response('event: error\ndata: {"detail":"No.","request_id":"r1"}\n\n'));
  const events = [];
  const signal = new AbortController().signal;
  const history = [{ question: "a", answer: "b" }];
  for await (const event of ask({ question: "q", history, documentIds: ["d1"], signal })) {
    events.push(event);
  }
  expect(events).toEqual([{ type: "error", detail: "No.", request_id: "r1" }]);
  expect(calls[1]).toMatchObject({ method: "POST", url: `${API}/questions` });
  expect(JSON.parse(calls[1].body as string)).toEqual({
    question: "q",
    history,
    document_ids: ["d1"],
  });
});

test("stopping before the answer starts is not an error of the server", async () => {
  localStorage.setItem("visitor-token", "t");
  const stop = new AbortController();
  serve((_, init) => {
    stop.abort();
    return Promise.reject(init.signal?.reason);
  });
  const answer = ask({ question: "q", history: [], documentIds: null, signal: stop.signal });
  await expect(answer.next()).rejects.toMatchObject({ name: "AbortError" });
});

test("two tabs create one visitor", async () => {
  // one lock for both, as the browser has: each holder starts when the one before is done
  let last: Promise<unknown> = Promise.resolve();
  const request = (_: string, __: LockOptions, hold: () => Promise<unknown>) => {
    const mine = last.then(hold);
    last = mine.catch(() => {});
    return mine;
  };
  vi.stubGlobal("navigator", { locks: { request } });
  vi.resetModules();
  const one = await import("./api");
  vi.resetModules();
  const two = await import("./api");

  serve(() => json([]));
  await Promise.all([one.listDocuments(), two.listDocuments()]);
  expect(visitorsMade()).toBe(1);

  // both learn that the token is unknown
  calls = [];
  localStorage.setItem("visitor-token", "old");
  serve((token) => (token === "Bearer old" ? unauthorized() : json([])));
  await Promise.all([one.listDocuments(), two.listDocuments()]);
  expect(visitorsMade()).toBe(1);
});

/** A module of its own, in a browser with these locks. */
async function withLocks(request: (...args: never[]) => Promise<unknown>) {
  vi.stubGlobal("navigator", { locks: { request } });
  vi.resetModules();
  return import("./api");
}

test("a browser that blocks site data refuses the lock too, and still gets a visitor", async () => {
  for (const method of ["getItem", "setItem"] as const) {
    vi.spyOn(Storage.prototype, method).mockImplementation(() => {
      throw new DOMException("Blocked.", "SecurityError");
    });
  }
  const fresh = await withLocks(() =>
    Promise.reject(new DOMException("Blocked.", "SecurityError")),
  );
  serve(() => json([]));
  await fresh.listDocuments();
  await fresh.listDocuments();
  expect(visitorsMade()).toBe(1);
});

test("a tab stops waiting for the lock of another after 10 seconds", async () => {
  const waited = new AbortController();
  const timeout = vi.spyOn(AbortSignal, "timeout").mockReturnValue(waited.signal);
  // held elsewhere and never let go
  const fresh = await withLocks(
    (_: string, { signal }: LockOptions) =>
      new Promise((_, reject) => {
        signal?.addEventListener("abort", () => reject(signal.reason));
      }),
  );
  serve(() => json([]));
  const list = fresh.listDocuments();
  expect(timeout).toHaveBeenCalledExactlyOnceWith(10_000);
  expect(calls).toEqual([]);
  waited.abort();
  await list;
  expect(visitorsMade()).toBe(1);
});

test("a refusal under the lock is passed on, not tried again without it", async () => {
  const fresh = await withLocks((_: string, __: LockOptions, hold: () => Promise<unknown>) =>
    hold(),
  );
  vi.stubGlobal("fetch", async (url: string) => {
    calls.push({ method: "POST", url, token: null, body: null, init: {} });
    return json({ detail: "Too many.", request_id: "r" }, 429);
  });
  await expect(fresh.listDocuments()).rejects.toMatchObject({ status: 429 });
  expect(calls).toHaveLength(1);
});
