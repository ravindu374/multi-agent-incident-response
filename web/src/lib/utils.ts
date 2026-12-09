import { createCn } from "cn/config";

/**
 * Joins class names and drops the earlier of two conflicting Tailwind classes (`cn("h-10", "h-8")` is `h-8`).
 *
 * Our type scale (web/DESIGN.md section 4) is registered as font sizes: unregistered, `text-body` would look
 * like a text color and `cn("text-body text-fg")` would silently drop it.
 */
export const cn = createCn({
  extend: { classGroups: { "font-size": [{ text: ["meta", "body", "display", "hero", "label"] }] } },
});
