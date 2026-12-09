"use client";

import clsx from "clsx";
import { Bot, LayoutDashboard, Power, ShieldCheck } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";

import { api, API_URL, type Ready, type SwitchMode } from "@/lib/api";
import { SWITCH } from "@/lib/format";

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
    <nav className="flex gap-1 md:flex-col">
      {NAV.map(({ href, label, icon: Icon }) => {
        const active = href === "/" ? path === "/" || path.startsWith("/runs") : path.startsWith(href);
        return (
          <Link
            key={href} href={href}
            className={clsx("flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium",
              active ? "bg-panel-2 text-fg" : "text-muted hover:bg-panel-2 hover:text-fg")}
          >
            <Icon className="h-4 w-4" aria-hidden />
            <span>{label}</span>
            {href === "/approvals" && pending > 0 && (
              <span className="ml-auto rounded-full bg-amber-500 px-1.5 text-xs font-semibold text-white">{pending}</span>
            )}
            {href === "/gateway" && mode && mode !== "on" && (
              <span className={clsx("ml-auto rounded-full px-1.5 text-xs font-semibold", SWITCH[mode].className)}>
                {SWITCH[mode].label.toLowerCase()}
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
    <div className="space-y-1 text-xs text-muted">
      <div className="flex items-center gap-2">
        <span className={clsx("h-2 w-2 rounded-full", ok ? "bg-emerald-500" : down ? "bg-rose-500" : "bg-amber-500")} aria-hidden />
        {down ? `service unreachable at ${API_URL}` : ok ? "service connected, live" : "connecting…"}
      </div>
      {ready && !down && (
        <>
          <div>executor: {ready.executor}</div>
          {ready.gateway && <div>kill switch: {SWITCH[ready.gateway].label.toLowerCase()}</div>}
          <div>
            history agent: {ready.history}
            {ready.memory != null && ` · remembers ${ready.memory} incident${ready.memory === 1 ? "" : "s"}`}
          </div>
          <div>agents available: {ready.agents_available}/{ready.agents}</div>
          <div>runs: {ready.durable ? "survive restarts (LangGraph)" : "in memory (lost on restart)"}</div>
        </>
      )}
    </div>
  );
}

export function Shell({ children }: { children: ReactNode }) {
  return (
    <FeedProvider>
      <div className="min-h-screen md:grid md:grid-cols-[15rem_1fr]">
        <aside className="flex flex-col gap-6 border-b border-line bg-panel px-4 py-4 md:sticky md:top-0 md:h-screen md:border-b-0 md:border-r">
          <div>
            <div className="text-sm font-semibold text-fg">a2a-oncall</div>
            <div className="text-xs text-muted">multi-agent incident response</div>
          </div>
          <Nav />
          <div className="mt-auto hidden md:block"><ServiceStatus /></div>
        </aside>
        <main className="min-w-0 px-4 py-6 md:px-8">{children}</main>
      </div>
      <Notices />
    </FeedProvider>
  );
}
