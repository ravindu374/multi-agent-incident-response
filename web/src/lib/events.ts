"use client";

import { useEffect, useRef, useState } from "react";

import { EVENT_NAMES, type RunEvent } from "./api";

export type StreamState = "connecting" | "live" | "reconnecting" | "closed";

/**
 * Follow a server-sent event stream. The browser's EventSource reconnects by itself and sends the last
 * event id it saw, so the service replays only what was missed. `closeOn` names the event after which
 * the stream is over (a run's "finished"); without it the stream is followed until the page goes away.
 */
export function useEventStream(url: string | null, onEvent: (event: RunEvent) => void, closeOn?: string) {
  const [state, setState] = useState<StreamState>("connecting");
  const handler = useRef(onEvent);
  handler.current = onEvent;

  useEffect(() => {
    if (!url) return;
    setState("connecting");
    const source = new EventSource(url);
    const listen = (message: MessageEvent<string>) => {
      const event = JSON.parse(message.data) as RunEvent;
      handler.current(event);
      if (closeOn && event.event === closeOn) {
        source.close(); // the run is over: do not let EventSource reconnect forever
        setState("closed");
      }
    };
    for (const name of EVENT_NAMES) source.addEventListener(name, listen as EventListener);
    source.onopen = () => setState("live");
    source.onerror = () => setState(source.readyState === EventSource.CLOSED ? "closed" : "reconnecting");
    return () => source.close();
  }, [url, closeOn]);

  return state;
}
