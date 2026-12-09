"use client";

import { Bot, Power, X } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import type { RunEvent } from "@/lib/api";
import { describe } from "@/lib/format";

import { useFeed } from "./Feed";

const SHOW_MS = 15_000;
const FRESH_MS = 30_000; // older events are history replayed when the page connects, not news

interface Notice {
  key: string;
  event: RunEvent;
  until: number;
}

function worthANotice(e: RunEvent): boolean {
  return (e.event === "stage_started" && e.data.by === "automatic") || e.event === "kill_switch";
}

/**
 * Pop-up notices for the two things an operator should not miss while looking at another page: a fix that
 * runs without anyone being asked, and the kill switch changing.
 */
export function Notices() {
  const { events } = useFeed();
  const [notices, setNotices] = useState<Notice[]>([]);
  const seen = useRef(new Set<string>());

  useEffect(() => {
    const now = Date.now();
    const fresh: Notice[] = [];
    for (const e of events) {
      const key = `${e.run_id}-${e.id}`;
      if (seen.current.has(key)) continue;
      seen.current.add(key);
      if (worthANotice(e) && now - new Date(e.at).getTime() < FRESH_MS) fresh.push({ key, event: e, until: now + SHOW_MS });
    }
    if (fresh.length) setNotices((old) => [...old, ...fresh].slice(-4));
  }, [events]);

  useEffect(() => {
    if (notices.length === 0) return;
    const timer = setInterval(() => setNotices((old) => old.filter((n) => n.until > Date.now())), 1000);
    return () => clearInterval(timer);
  }, [notices.length]);

  const dismiss = (key: string) => setNotices((old) => old.filter((n) => n.key !== key));

  return (
    <div aria-live="polite" className="pointer-events-none fixed bottom-4 right-4 z-50 flex w-[22rem] max-w-[calc(100vw-2rem)] flex-col gap-2">
      {notices.map(({ key, event }) => {
        const automatic = event.event === "stage_started";
        const line = describe(event);
        const Icon = automatic ? Bot : Power;
        return (
          <div key={key} role="status" className="pointer-events-auto rounded-xl border border-line bg-panel p-3 shadow-lg">
            <div className="flex items-start gap-2.5">
              <Icon className="mt-0.5 h-4 w-4 shrink-0 text-accent" aria-hidden />
              <div className="min-w-0 flex-1 text-sm">
                <div className="font-medium text-fg">{automatic ? "A fix is running on its own" : "Kill switch changed"}</div>
                <div className="text-muted">{line.text}</div>
                {line.detail && <div className="truncate text-xs text-faint" title={line.detail}>{line.detail}</div>}
                {automatic && (
                  <div className="mt-1 text-xs text-faint">
                    No one was asked: this kind of fix earned it. Pause automatic fixes on the gateway page.
                  </div>
                )}
                <div className="mt-1.5 flex gap-3 text-xs">
                  {automatic && <Link href={`/runs/${event.run_id}`} className="text-accent hover:underline">Open the run</Link>}
                  <Link href="/gateway" className="text-accent hover:underline">Open the gateway</Link>
                </div>
              </div>
              <button type="button" onClick={() => dismiss(key)} aria-label="Dismiss" className="rounded p-0.5 text-faint hover:bg-panel-2 hover:text-fg">
                <X className="h-3.5 w-3.5" aria-hidden />
              </button>
            </div>
          </div>
        );
      })}
    </div>
  );
}
