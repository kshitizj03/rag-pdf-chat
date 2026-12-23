import { useEffect, useState } from "react";
import { isAwake } from "./api";

/** "away" once it hasn't answered for two minutes. */
export type Server = "checking" | "starting" | "ready" | "away";

const SLOW_MS = 2000; // awake, it answers sooner
const GIVE_UP_MS = 120_000;
const LONGEST_PAUSE_MS = 8000;

/** What the visitor reads about it. */
export const SERVER_NEWS: Record<Server, string> = {
  checking: "",
  starting:
    "The server was asleep and is starting. This takes about half a minute. The sample questions work now.",
  ready: "",
  away: "Live questions aren't available right now. The sample questions still work.",
};

/** The free host stops the server when nobody visits. Asking wakes it. Call `ask` to begin anew. */
export function useServer(): [server: Server, ask: () => void] {
  const [server, setServer] = useState<Server>("checking");
  const [round, setRound] = useState(0);

  // biome-ignore lint/correctness/useExhaustiveDependencies: every round asks from the beginning
  useEffect(() => {
    const asking = new AbortController();
    const { signal } = asking;
    const slow = setTimeout(() => setServer("starting"), SLOW_MS);
    const end = setTimeout(() => {
      asking.abort();
      setServer("away");
    }, GIVE_UP_MS);
    async function ask() {
      for (let pause = 1000; !signal.aborted; pause = Math.min(2 * pause, LONGEST_PAUSE_MS)) {
        const awake = await isAwake(signal);
        if (signal.aborted) return;
        if (awake) {
          clearTimeout(slow);
          clearTimeout(end);
          return setServer("ready");
        }
        await new Promise((resolve) => setTimeout(resolve, pause));
      }
    }
    ask();
    return () => {
      asking.abort();
      clearTimeout(slow);
      clearTimeout(end);
    };
  }, [round]);

  // once more when the visitor comes back, without another word if it's still away
  useEffect(() => {
    if (server !== "away") return;
    const asking = new AbortController();
    const { signal } = asking;
    async function ask() {
      if (!document.hidden && (await isAwake(signal)) && !signal.aborted) setServer("ready");
    }
    document.addEventListener("visibilitychange", ask, { signal });
    window.addEventListener("online", ask, { signal });
    return () => asking.abort();
  }, [server]);

  const askAnew = () => {
    setServer("starting");
    setRound((round) => round + 1);
  };
  return [server, askAnew];
}
