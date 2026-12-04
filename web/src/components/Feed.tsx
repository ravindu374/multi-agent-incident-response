"use client";

import { createContext, useCallback, useContext, useState, type ReactNode } from "react";

import { API, type RunEvent } from "@/lib/api";
import { useEventStream, type StreamState } from "@/lib/events";

interface Feed {
  events: RunEvent[]; // the most recent steps of every run, oldest first
  tick: number; // goes up on every event: pages refetch when it changes
  state: StreamState;
}

const FeedContext = createContext<Feed>({ events: [], tick: 0, state: "connecting" });
const KEEP = 300;

/** One connection to the service's global event stream, shared by every page. */
export function FeedProvider({ children }: { children: ReactNode }) {
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [tick, setTick] = useState(0);
  const push = useCallback((e: RunEvent) => {
    setEvents((old) => (old.length >= KEEP ? [...old.slice(old.length - KEEP + 1), e] : [...old, e]));
    setTick((t) => t + 1);
  }, []);
  const state = useEventStream(`${API}/events`, push);
  return <FeedContext.Provider value={{ events, tick, state }}>{children}</FeedContext.Provider>;
}

export function useFeed(): Feed {
  return useContext(FeedContext);
}
