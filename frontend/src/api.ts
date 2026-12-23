import type { AnswerEvent } from "./answer";
import { readEvents } from "./stream";

export type Document = {
  id: string;
  filename: string;
  size_bytes: number;
  page_count: number | null;
  pages_done: number;
  status: "queued" | "processing" | "ready" | "failed";
  error: string | null;
  shared: boolean;
  delete_after: string | null;
};

export type Turn = { question: string; answer: string };

/** A highlight, as fractions of the page's width and height. */
export type Box = [x0: number, y0: number, x1: number, y1: number];

/** Its message is meant for the visitor. Status 0 means that the server could not be reached. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    detail: string,
    readonly requestId?: string,
  ) {
    super(detail);
  }
}

const API = import.meta.env.VITE_API_URL;
const TOKEN = "visitor-token";
/** How long a tab waits while another one creates the visitor. */
const LOCK_WAIT_MS = 10_000;
/** The host keeps a request while the server starts, but one that is lost must not use up the time. */
const HEALTH_WAIT_MS = 30_000;
/** Only set if the token could not be stored. */
let unstored: string | undefined;

/** Whether it answers and has its database. */
export async function isAwake(signal: AbortSignal): Promise<boolean> {
  // not AbortSignal.any, which browsers have only since 2024
  const request = new AbortController();
  const stop = () => request.abort();
  signal.addEventListener("abort", stop);
  const timer = setTimeout(stop, HEALTH_WAIT_MS);
  const init: RequestInit = { signal: request.signal, cache: "no-store" };
  // only what the request itself throws means that nobody answers
  const response = await fetch(`${API}/api/health`, init).catch(() => null);
  clearTimeout(timer);
  signal.removeEventListener("abort", stop);
  return !!response?.ok;
}

export async function listDocuments(): Promise<Document[]> {
  return (await request("/api/documents")).json();
}

export async function uploadDocument(file: File): Promise<Document> {
  const body = new FormData();
  body.append("file", file);
  return (await request("/api/documents", { method: "POST", body })).json();
}

export async function deleteDocument(id: string): Promise<void> {
  await request(`/api/documents/${id}`, { method: "DELETE" });
}

/** An object URL, which the caller has to revoke. */
export async function pageImage(
  id: string,
  page: number,
  init: Pick<RequestInit, "signal" | "cache">,
): Promise<string> {
  const response = await request(`/api/documents/${id}/pages/${page}.png`, init);
  return URL.createObjectURL(await response.blob());
}

export async function boxes(
  id: string,
  page: number,
  passage: number,
  pieces: string[],
  signal: AbortSignal,
): Promise<Box[]> {
  const path = `/api/documents/${id}/pages/${page}/boxes`;
  const response = await request(path, { ...post({ passage, pieces }), signal });
  return (await response.json()).boxes;
}

/** Throws an ApiError if the question is refused, and an AbortError once `signal` is aborted. */
export async function* ask({
  question,
  history,
  documentIds,
  signal,
}: {
  question: string;
  history: Turn[];
  documentIds: string[] | null;
  signal: AbortSignal;
}): AsyncGenerator<AnswerEvent> {
  const body = { question, history, document_ids: documentIds };
  const response = await request("/api/questions", { ...post(body), signal });
  yield* readEvents(response.body as ReadableStream<Uint8Array>);
}

function post(body: unknown): RequestInit {
  return {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
}

async function request(path: string, init: RequestInit = {}): Promise<Response> {
  let token = storedToken() ?? (await newToken(null));
  let response = await send(path, init, token);
  if (response.status === 401) {
    token = await newToken(token);
    response = await send(path, init, token);
  }
  return accepted(response);
}

// a browser can refuse the storage, or every access to it
function storedToken(): string | null {
  try {
    return unstored ?? localStorage.getItem(TOKEN);
  } catch {
    return null;
  }
}

function store(token: string) {
  try {
    localStorage.setItem(TOKEN, token);
    unstored = undefined;
  } catch {
    unstored = token;
  }
}

let creating: Promise<string> | undefined;

/**
 * A token in place of `unknown`. Requests at the same time, in this tab or another, share one, or an
 * upload could belong to a token that is lost.
 */
function newToken(unknown: string | null): Promise<string> {
  const create = async () => {
    // another request or tab may have stored one in the meantime
    const current = storedToken();
    if (current && current !== unknown) return current;
    const response = await accepted(await send("/api/visitors", { method: "POST" }));
    const { token }: { token: string } = await response.json();
    store(token);
    return token;
  };
  creating ??= alone(create).finally(() => {
    creating = undefined;
  });
  return creating;
}

/** `create` while no other tab runs it, or all the same if the browser can't arrange that. */
async function alone(create: () => Promise<string>): Promise<string> {
  let held = false;
  try {
    // not in every browser, and not on a page served over plain http
    if (!navigator.locks) return await create();
    // the signal ends the waiting only: a lock that is held stays
    const signal = AbortSignal.timeout(LOCK_WAIT_MS);
    return await navigator.locks.request("visitor", { signal }, () => {
      held = true;
      return create();
    });
  } catch (error) {
    // refused when site data is blocked, and aborted after the wait. An error of `create` stays
    if (held || !navigator.locks) throw error;
    return create();
  }
}

async function send(path: string, init: RequestInit, token?: string): Promise<Response> {
  const headers = new Headers(init.headers);
  if (token) headers.set("Authorization", `Bearer ${token}`);
  try {
    return await fetch(API + path, { ...init, headers });
  } catch (error) {
    if ((error as Error).name === "AbortError") throw error;
    throw new ApiError(0, "The server can't be reached. Try again in a moment.");
  }
}

async function accepted(response: Response): Promise<Response> {
  if (response.ok) return response;
  const body = await response.json().catch(() => null); // a proxy's error page isn't JSON
  throw new ApiError(
    response.status,
    body?.detail ?? "Something went wrong. Try again in a moment.",
    body?.request_id,
  );
}
