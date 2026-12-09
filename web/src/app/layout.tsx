import type { Metadata } from "next";
import { Bricolage_Grotesque, JetBrains_Mono, Public_Sans } from "next/font/google";
import type { ReactNode } from "react";

import { Shell } from "@/components/Shell";

import "./globals.css";

// The three fonts of web/DESIGN.md. next/font downloads them at build time and serves them from this app.
// adjustFontFallback: false, because next/font's automatic fallback font is built from Arial.
const display = Bricolage_Grotesque({
  subsets: ["latin"], axes: ["opsz"], variable: "--font-bricolage", fallback: ["sans-serif"], adjustFontFallback: false,
});
const body = Public_Sans({ subsets: ["latin"], variable: "--font-public", fallback: ["sans-serif"], adjustFontFallback: false });
const mono = JetBrains_Mono({ subsets: ["latin"], variable: "--font-jetbrains", fallback: ["monospace"], adjustFontFallback: false });

export const metadata: Metadata = {
  title: "a2a-oncall operations",
  description: "Live incident investigation by specialist AI agents, with human approval for risky fixes.",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en" className={`${display.variable} ${body.variable} ${mono.variable}`}>
      <body className="bg-bg font-sans text-body text-fg antialiased">
        <Shell>{children}</Shell>
      </body>
    </html>
  );
}
