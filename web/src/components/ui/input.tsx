import * as React from "react"

import { cn } from "@/lib/utils"

// shadcn/ui's Input, restyled to web/DESIGN.md: h-10 (h-8 with className), body text, one radius, the
// dominant color for focus.
function Input({ className, type, ...props }: React.ComponentProps<"input">) {
  return (
    <input
      type={type}
      data-slot="input"
      className={cn(
        "h-10 w-full min-w-0 rounded-lg border border-line bg-panel px-4 text-body text-fg transition-colors outline-none placeholder:text-faint focus-visible:border-dominant disabled:pointer-events-none disabled:cursor-not-allowed disabled:opacity-50 aria-invalid:border-bad",
        className
      )}
      {...props}
    />
  )
}

export { Input }
