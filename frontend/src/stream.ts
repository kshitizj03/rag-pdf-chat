import type { AnswerEvent } from "./answer";

/** The events of an answer. The last one is always `done` or `error`, unless reading is aborted. */
export async function* readEvents(body: ReadableStream<Uint8Array>): AsyncGenerator<AnswerEvent> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let rest = "";
  let type = "";
  let data = "";
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      const lines = (rest + decoder.decode(value, { stream: true })).split("\n");
      rest = lines.pop() ?? "";
      for (const line of lines.map((line) => line.replace(/\r$/, ""))) {
        if (line.startsWith("event:")) type = line.slice(6).trim();
        else if (line.startsWith("data:")) data += (data && "\n") + line.slice(5);
        else if (line === "" && data) {
          const event = { ...JSON.parse(data), type } as AnswerEvent;
          data = "";
          yield event;
          if (type === "done" || type === "error") return;
        }
      }
    }
  } catch (error) {
    if ((error as Error).name === "AbortError") throw error;
  } finally {
    // tells the server to stop, and does nothing if the stream has ended
    reader.cancel().catch(() => {});
  }
  yield {
    type: "error",
    detail: "The connection was lost before the answer was complete.",
    request_id: null,
  };
}
