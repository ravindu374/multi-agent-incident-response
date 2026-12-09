# DESIGN.md: rules for the a2a-oncall dashboard

Every UI change in `web/` follows these rules. Read this file before designing or editing a screen. When a
rule and a screen disagree, the rule wins and the screen is fixed.

Stack: Next.js 16.3.3 (App Router), React 19.2.8, Tailwind CSS 4 with no `tailwind.config.*` (the theme lives
in `src/app/globals.css` under `@theme inline`), shadcn/ui (Radix base) for primitives, `cn` for class
joining, `lucide-react` for icons. The `@/*` import alias points to `src/*`. Every screen follows these rules
as of 2026-12-09 (see [Status](#status)).

---

## 1. Fonts

| Role | Font | Weights used | Where |
|---|---|---|---|
| Display | **Bricolage Grotesque** (variable, wght 200-800, opsz 12-96) | 200 and 800 only | page titles, metric values, the one hero figure per screen |
| Body | **Public Sans** (variable, wght 100-900) | 400 and 800 only | running text, tables, labels, controls |
| Mono | **JetBrains Mono** (variable, wght 100-800) | 400 only | ids, hashes, action parameters, code |

**Never use:** Inter, Roboto, Open Sans, Arial, system-ui, or the system font's aliases (`-apple-system`,
`BlinkMacSystemFont`, `ui-sans-serif`, "Segoe UI"). That includes font stacks and fallbacks: a stack may end
only in the generic `sans-serif` or `monospace`.

Load the fonts with `next/font/google` in `src/app/layout.tsx`, never from a `<link>` or a CDN. next/font
downloads them at build time and serves them from the app:

```tsx
import { Bricolage_Grotesque, JetBrains_Mono, Public_Sans } from "next/font/google";

// adjustFontFallback: false — the automatic metric fallback is built from Arial, which is banned
const display = Bricolage_Grotesque({
  subsets: ["latin"], axes: ["opsz"], variable: "--font-bricolage", fallback: ["sans-serif"], adjustFontFallback: false,
});
const body = Public_Sans({ subsets: ["latin"], variable: "--font-public", fallback: ["sans-serif"], adjustFontFallback: false });
const mono = JetBrains_Mono({ subsets: ["latin"], variable: "--font-jetbrains", fallback: ["monospace"], adjustFontFallback: false });

// <html lang="en" className={`${display.variable} ${body.variable} ${mono.variable}`}>
```

```css
@theme inline {
  --font-display: var(--font-bricolage), sans-serif;
  --font-sans: var(--font-public), sans-serif;      /* the default for body text */
  --font-mono: var(--font-jetbrains), monospace;
}
```

Utilities: `font-display`, `font-sans` (the default), `font-mono`. The compiled CSS still contains Tailwind's
own system-font list as the fallback of `var(--default-font-family, ...)`; it never applies, because
`--default-font-family` is always set to Public Sans.

## 2. Color

**One dominant color and one accent color.** Everything else is neutral. All colors are CSS variables in
`src/app/globals.css`, exposed to Tailwind through `@theme inline`. Components never use Tailwind palette
classes (`bg-sky-500`, `text-emerald-700`, ...) or hex values in class names.

| Variable | Light | Dark | Job |
|---|---|---|---|
| `--dominant` | `#0b4f5c` (petrol) | `#6cc4cf` | identity and structure: the active nav item, primary buttons, focus rings, the rule under a page title, selected rows |
| `--dominant-ink` | `#ffffff` | `#06262c` | text and icons on a `--dominant` fill |
| `--accent` | `#1d6fd8` (signal blue, the current accent) | `#5aa8ff` | the one thing on the screen that is live or needs a click now: links, "Run", the live dot, the automatic-fix notice |
| `--accent-ink` | `#ffffff` | `#06182e` | text on an `--accent` fill |
| `--bg` `--panel` `--panel-2` | `#f4f6f9` `#ffffff` `#eef1f5` | `#0b0e14` `#11151d` `#181d27` | surfaces, darkest to lightest step |
| `--line` | `rgba(15,23,42,.1)` | `rgba(255,255,255,.09)` | 1px borders and dividers |
| `--fg` `--muted` `--faint` | `#111827` `#4b5563` `#8a94a3` | `#e6e9ee` `#a3acb9` `#6b7483` | text, strongest to weakest |

Proportions on any screen: about 70% neutral, 25% dominant, 5% accent. **If two things on one screen want
the accent, one of them is wrong.**

Two kinds of color carry meaning rather than decoration, and are exempt from the two-color count:

- **Status** (`--ok` `#157f4a` / `#4cc38a`, `--warn` `#a86400` / `#f0b44c`, `--bad` `#c0362c` / `#ff7b72`):
  only for the state of a run, a check or the kill switch, always next to a word or an icon (never color
  alone), as a 15%-tint background with full-strength text. "In progress" states use `--dominant`, not a
  fourth status hue.
- **Data** (`--data-network` `#257de0`, `--data-data` `#f47230`, `--data-infra` `#00a884`,
  `--data-security` `#d99a00`, read through `DOMAIN_COLOR` in `src/lib/format.ts`): only inside data marks
  (the domain dot, probability bars, charts). Never on a button, background or border.

Status and tone classes are defined once in `src/lib/format.ts` (`STATUS`, `RISK_CLASS`, `SWITCH`,
`TONE_TEXT`); use those maps instead of writing `bg-ok/15 text-ok` again.

**Banned:** purple and indigo anywhere ("Escalated" is `--warn`), and purple or indigo gradients on white in
particular. No gradient backgrounds at all on UI surfaces.

## 3. Spacing: an 8px rhythm

Tailwind's spacing unit is 4px (`--spacing: 0.25rem`), so only **even steps** are allowed:

| Step | 2 | 4 | 6 | 8 | 10 | 12 | 16 | 20 | 24 |
|---|---|---|---|---|---|---|---|---|---|
| px | 8 | 16 | 24 | 32 | 40 | 48 | 64 | 80 | 96 |

- Step `1` (4px) is allowed **inside one control only**: an icon-to-label gap, a badge's vertical padding.
  The `-ml-px -mt-px` in `MetricStrip` is a 1px border overlap, not spacing.
- **Banned:** `0.5`, `1.5`, `2.5`, `3`, `3.5`, `5`, `7`, `9`, `11`, and arbitrary values like `gap-[10px]`.
- Line heights, control heights and row heights are multiples of 8 as well: controls `h-8` (32px) or `h-10`
  (40px); table rows 40px (`py-2` plus a 24px line).
- Default gaps: 8px inside a group, 16px between groups, 24px between panels, 48px between page sections.

## 4. Type scale: 3x jumps, weight extremes

Three tiers, each **3x** the one below. Hierarchy comes from size jumps and from weight extremes, never from
small steps (no 1.25x or 1.5x ladders) or middle weights.

| Token | Size / line height | Weight | Font | Use |
|---|---|---|---|---|
| `text-label` | 12px / 16px | 800, uppercase, tracking 0.08em | body | labels, table headers, card titles, buttons, chips (a utility in `globals.css`) |
| `text-meta` | 12px / 16px | 400 | body | small print: timestamps, ids, hints, the detail line under a timeline entry |
| `text-body` | 16px / 24px | 400; 800 for emphasis | body | everything you read |
| `text-display` | 48px / 56px | 200; 800 for one word or figure | display | page titles, metric values |
| `text-hero` | 144px / 144px | 200 | display | at most one per screen (e.g. the kill-switch state, the active-incident count) |

16 → 48 → 144 is the scale (12px is the small-print and label variant of the body tier); nothing in between.
**Banned:** 11, 14, 18, 20, 24, 30 and 36px, and the weights 300, 500, 600, 700 and 900. Mono text uses the
meta or body size only. Emphasis inside a title is `<strong className="font-extrabold">` on one word.

```css
@theme inline {
  --text-meta: 0.75rem;   --text-meta--line-height: 1rem;
  --text-body: 1rem;      --text-body--line-height: 1.5rem;
  --text-display: 3rem;   --text-display--line-height: 3.5rem;
  --text-hero: 9rem;      --text-hero--line-height: 9rem;
}
```

The block starts with `--text-*: initial;`, so `text-sm`, `text-xl` and the rest do not exist: using one
produces no CSS at all.

**`cn` must know these names.** `cn` (like tailwind-merge) treats an unknown `text-*` class as a text color,
so `cn("text-body text-fg")` would drop `text-body`. `src/lib/utils.ts` registers `meta`, `body`, `display`,
`hero` and `label` as font sizes; add a new size token there too.

## 5. Shape, depth, layout

- **One radius:** 8px (`rounded-lg`) for controls and panels. `rounded-full` only for status pills and
  dots. No `rounded-xl` or larger.
- **No shadows on anything in the page flow.** Surfaces are separated by a 1px `--line` border and a
  background step (`bg` → `panel` → `panel-2`). One shadow token exists, for floating layers only
  (notices, menus, dialogs): the `shadow-float` utility, `0 12px 32px rgb(0 0 0 / 0.24)` (0.56 in dark
  mode; the value lives in `--float-shadow`).
- **Left-aligned and asymmetric.** Every page starts with `PageHeader`: the title (`text-display`, weight 200)
  top left, a short `--dominant` rule, the description, and on the right at most one figure. Split screens
  unevenly (`lg:grid-cols-[1fr_24rem]`), not into equal columns.
- **Metrics are a strip, not tiles:** `MetricStrip`, one panel with `text-display` 200 figures, `text-label`
  labels and 1px dividers; or one hero figure. Today's heroes: the active-incident count (Operations) and the
  kill-switch state (Gateway).
- Prose stays under 72 characters per line (`max-w-prose` or narrower).

## 6. Components: reuse before you write

### Project components (use these)

| Import | Exports | What it is |
|---|---|---|
| `@/components/ui` | `PageHeader({ title, description?, eyebrow?, action? })` | the top of every page (section 5) |
| | `Card({ title?, action?, children, className?, flush? })` | a titled panel; `flush` drops the padding for tables |
| | `MetricStrip({ items: Metric[] })`, `Metric` = `{ label, value, unit?, hint?, strong?: Tone }` | figures in one strip; `strong` = weight 800 in that tone, for the one figure that needs attention |
| | `StatusBadge({ status })`, `RiskBadge({ risk })`, `Chip({ children })` | run-status pill, risk pill, plain mono chip |
| | `DomainDot({ domain })`, `ProbBars({ probs })` | the domain's data color + name; routing probabilities |
| | `Timeline({ events, showRun?, empty? })` | plain-language event timeline |
| | `Th`, `Td` | table cells with the 40px row rhythm |
| | `Meta`, `SectionLabel`, `Empty`, `Problem` | small print, a label inside a card, an empty state, an error line |
| `@/components/ApprovalCard` | `ApprovalCard({ approval, precedents?, onDecided?, showRunLink? })` | approve / reject a stage, bound to its stage hash |
| `@/components/Feed` | `FeedProvider`, `useFeed()` → `{ events, tick, state }` | the one shared live-event connection |
| `@/components/Shell` | `Shell` | sidebar, navigation, service status; already wraps every page |
| `@/components/Notices` | `Notices` | pop-up notices (automatic fixes, kill switch); mounted once in `Shell` |
| `@/lib/api` | `api`, `API`, `API_URL`, `EVENT_NAMES`, all response types | typed client for the service |
| `@/lib/events` | `useEventStream(url, onEvent, closeOn?)` | an SSE stream with reconnects |
| `@/lib/format` | `describe`, `STATUS`, `RISK_CLASS`, `SWITCH`, `TONE_TEXT`, `DOMAIN_COLOR`, `pct`, `clock`, `ago`, `minutes`, `minutesParts`, `actionText`, `Tone` | wording, formatting and the status-color maps |
| `@/lib/operator` | `savedOperator()`, `saveOperator(name)` | the operator name kept in the browser |
| `@/lib/utils` | `cn(...)` | join classes, later conflicting class wins; knows our type tokens |
| `lucide-react` | icons | the only icon set |

Page-local, not exported yet: `SwitchCard` and `AuditTable` (`src/app/gateway/page.tsx`), `StartIncident`
(`src/app/page.tsx`). Move one into `src/components/` before using it on a second page.

### shadcn/ui primitives (installed)

`components.json` (style `radix-nova`, Radix base, lucide icons) and these, restyled to the rules:

| Import | Exports | Notes |
|---|---|---|
| `@/components/ui/button` | `Button`, `buttonVariants` | variants `default` (dominant), `accent`, `outline`, `ghost`, `ok`, `destructive`, `link`; sizes `default` h-10, `sm` h-8, `icon`, `icon-sm`; caption is `text-label` |
| `@/components/ui/input` | `Input` | h-10, body text, dominant border on focus |
| `@/components/ui/label` | `Label` | `text-label`, muted; pair with `Input id` / `htmlFor` |

shadcn's color names are mapped onto ours in `globals.css`: `primary` = dominant, `ring` = dominant,
`background`/`card`/`popover` = panel, `border`/`input` = line, `destructive` = bad. **Its `muted` and
`accent` are not mapped:** in shadcn they are surfaces, here `muted` is a text color and `accent` is the
accent. Dark mode follows the system (`prefers-color-scheme`), not a `.dark` class, so shadcn's
`@custom-variant dark` line is deliberately absent.

Adding another primitive (`npx shadcn@latest add <name>`), then before it ships:

1. Change `import { cn } from "cn"` to `import { cn } from "@/lib/utils"`.
2. Replace `bg-muted` / `bg-accent` / `hover:bg-muted` with `bg-panel-2`, `text-muted-foreground` with
   `text-muted`, `text-accent-foreground` with `text-fg`; remove `dark:` classes.
3. Replace `text-sm` / `text-xs` / `font-medium` with `text-body`, `text-meta` or `text-label`; odd steps
   (`h-7`, `h-9`, `px-2.5`, `gap-1.5`) with even ones; `ring-3` focus rings with the dominant outline; any
   shadow except `shadow-float` on a floating layer.

Likely next: `table`, `alert-dialog` (to confirm a freeze), `tooltip`, `skeleton`.

## 7. Forbidden

- **Three rounded cards in a row**, or any row of equal rounded boxes; use the metrics strip (section 5).
- **Centered-everything heroes**: a centered title, centered subtitle and centered button stacked in the
  middle. Text starts on the left.
- **0.1-opacity drop shadows on everything** (Tailwind's `shadow-sm` is exactly this): borders and
  background steps instead, `--shadow-float` only on floating layers.
- Purple or indigo, gradients on white, gradient backgrounds.
- The banned fonts (section 1), middle weights, and type steps smaller than 3x (section 4).
- Off-rhythm spacing (section 3), Tailwind palette classes and raw hex values in components (section 2).

## Status

Applied to every screen on 2026-12-09 (Operations, incident, Approvals, Agents, Gateway, the sidebar and the
notices), checked in light and dark at 1440px and on a 390px phone width. A search of `src/` finds none of
the banned sizes, weights, palette classes, shadows, radii or odd spacing steps. Keep it that way: run the
checklist below on every change.

## Checklist before a UI change is done

- [ ] Only Bricolage Grotesque, Public Sans and JetBrains Mono; weights 200 / 400 / 800 only.
- [ ] Colors come from variables; one dominant, one accent; status and data colors only where they mean
      something.
- [ ] Every spacing, size and height is a multiple of 8px (4px only inside a control).
- [ ] Type sizes are 12, 16, 48 or 144px.
- [ ] No in-flow shadows, one radius, no row of equal rounded cards, nothing centered but the page column.
- [ ] Existing components and helpers reused (section 6); new primitives come from shadcn/ui, restyled with
      the three steps in section 6, not written by hand.
- [ ] `npx tsc --noEmit` and `npm run build` pass; light and dark checked.
