// Who is at the keyboard: every decision (an approval, a kill-switch change) is recorded with a name.
// Kept in this browser only, so it is typed once.

const OPERATOR_KEY = "a2a-oncall.operator";

export function savedOperator(): string {
  try {
    return localStorage.getItem(OPERATOR_KEY) ?? "";
  } catch {
    return "";
  }
}

export function saveOperator(name: string): void {
  try {
    localStorage.setItem(OPERATOR_KEY, name);
  } catch {
    /* private window: fine */
  }
}
