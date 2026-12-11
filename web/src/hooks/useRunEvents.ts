import { useEffect, useRef, useState } from "react";
import { runEventsUrl } from "../lib/api";
import { runEventTypes, type RunEvent } from "../types/api";

type Connection = "idle" | "connecting" | "live" | "reconnecting" | "closed" | "unavailable";

export function useRunEvents(
  runId: string | undefined,
  enabled: boolean,
  onEvent: (event: RunEvent) => void,
): Connection {
  const callback = useRef(onEvent);
  useEffect(() => {
    callback.current = onEvent;
  }, [onEvent]);

  const [connection, setConnection] = useState<Connection>("idle");

  useEffect(() => {
    if (!runId || !enabled) return;
    if (typeof EventSource === "undefined") {
      setConnection("unavailable");
      return;
    }

    setConnection("connecting");
    const source = new EventSource(runEventsUrl(runId));
    const receive = (message: MessageEvent<string>) => {
      const isDone = message.type === "done";
      if (isDone) {
        source.close();
        setConnection("closed");
      }
      let event: RunEvent | null;
      try {
        event = JSON.parse(message.data) as RunEvent | null;
      } catch {
        setConnection(isDone ? "closed" : "unavailable");
        return;
      }
      // The run-scoped stream returns the canonical UUID even for an aliased URL.
      if (event?.event_type === message.type) callback.current(event);
    };
    for (const name of runEventTypes) source.addEventListener(name, receive);
    source.onopen = () => setConnection("live");
    source.onerror = () => {
      setConnection(source.readyState === EventSource.CLOSED ? "unavailable" : "reconnecting");
    };

    return () => {
      for (const name of runEventTypes) source.removeEventListener(name, receive);
      source.close();
    };
  }, [runId, enabled]);

  return runId && enabled ? connection : "idle";
}
