"use client";

import { Bot, LayoutDashboard, Power, ShieldCheck } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";

import { api, API_URL, type Ready, type SwitchMode } from "@/lib/api";
import { SWITCH } from "@/lib/format";
import { cn } from "@/lib/utils";

import { FeedProvider, useFeed } from "./Feed";
import { Notices } from "./Notices";

const NAV = [
  { href: "/", label: "Operations", icon: LayoutDashboard },
  { href: "/approvals", label: "Approvals", icon: ShieldCheck },
  { href: "/agents", label: "Agents", icon: Bot },
  { href: "/gateway", label: "Gateway", icon: Power },
];

function Nav() {
  const path = usePathname();
  const { tick } = useFeed();
  const [pending, setPending] = useState(0);
  const [mode, setMode] = useState<SwitchMode | null>(null);
  useEffect(() => {
    api.approvals("pending").then((a) => setPending(a.length)).catch(() => setPending(0));
    api.ready().then((r) => setMode(r.gateway)).catch(() => setMode(null));
  }, [tick]);
  return (
    <nav className="flex flex-wrap gap-2 md:flex-col">
      {NAV.map(({ href, label, icon: Icon }) => {
        const active = href === "/" ? path === "/" || path.startsWith("/runs") : path.startsWith(href);
        return (
          <Link
            key={href} href={href} aria-current={active ? "page" : undefined}
            className={cn("flex h-10 items-center gap-2 rounded-lg px-4",
              active ? "bg-dominant font-extrabold text-dominant-ink" : "text-muted hover:bg-panel-2 hover:text-fg")}
          >
            <Icon className="size-4" aria-hidden />
            <span>{label}</span>
            {href === "/approvals" && pending > 0 && (
              <span className="ml-auto inline-flex h-6 min-w-6 items-center justify-center rounded-full bg-warn px-2 text-label text-panel">
                {pending}
              </span>
            )}
            {href === "/gateway" && mode && mode !== "on" && (
              <span className={cn("ml-auto inline-flex h-6 items-center rounded-full px-2 text-label",
                active ? "bg-dominant-ink text-dominant" : SWITCH[mode].className)}>
                {SWITCH[mode].label}
              </span>
            )}
          </Link>
        );
      })}
    </nav>
  );
}

function ServiceStatus() {
  const { state } = useFeed();
  const [ready, setReady] = useState<Ready | null>(null);
  const [down, setDown] = useState(false);
  useEffect(() => {
    let stop = false;
    const check = () => api.ready().then((r) => { if (!stop) { setReady(r); setDown(false); } })
      .catch(() => { if (!stop) setDown(true); });
    check();
    const timer = setInterval(check, 10000);
    return () => { stop = true; clearInterval(timer); };
  }, []);
  const ok = !down && state === "live";
  return (
    <div className="space-y-2 text-meta text-muted">
      <div className="flex items-center gap-2 text-fg">
        <span className={cn("size-2 rounded-full", ok ? "animate-pulse bg-accent" : down ? "bg-bad" : "bg-warn")} aria-hidden />
        {down ? `service unreachable at ${API_URL}` : ok ? "service connected, live" : "connecting…"}
      </div>
      {ready && !down && (
        <dl className="grid grid-cols-[auto_1fr] gap-x-2">
          <dt className="text-faint">executor</dt><dd>{ready.executor}</dd>
          {ready.gateway && <><dt className="text-faint">kill switch</dt><dd>{SWITCH[ready.gateway].label.toLowerCase()}</dd></>}
          <dt className="text-faint">history</dt>
          <dd>
            {ready.history}
            {ready.memory != null && ` · remembers ${ready.memory} incident${ready.memory === 1 ? "" : "s"}`}
          </dd>
          <dt className="text-faint">agents</dt><dd>{ready.agents_available}/{ready.agents} available</dd>
          <dt className="text-faint">runs</dt><dd>{ready.durable ? "survive restarts (LangGraph)" : "in memory (lost on restart)"}</dd>
        </dl>
      )}
    </div>
  );
}

export function Shell({ children }: { children: ReactNode }) {
  return (
    <FeedProvider>
      <div className="min-h-screen md:grid md:grid-cols-[16rem_1fr]">
        <aside className="flex flex-col gap-8 border-b border-line bg-panel p-4 md:sticky md:top-0 md:h-screen md:border-b-0 md:border-r">
          <div className="px-4 pt-2">
            <div className="font-display text-body font-extrabold tracking-tight text-fg">a2a-oncall</div>
            <div className="text-meta text-muted">multi-agent incident response</div>
          </div>
          <Nav />
          <div className="mt-auto hidden px-4 md:block"><ServiceStatus /></div>
        </aside>
        <main className="min-w-0 px-4 py-8 md:px-12">{children}</main>
      </div>
      <Notices />
    </FeedProvider>
  );
}
