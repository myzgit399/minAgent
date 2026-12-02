import { atom } from 'nanostores'

/** Shared display line window (post-response thinking + tool file/code preview).
 *  Mirrors `display.line_window` in config.yaml: default 10, 0 = unlimited.
 *  Desktop renders the panels as a fixed-height scroller of N rows rather than
 *  truncating content; the CLI clamps its text output to the same count. */
export const $lineWindow = atom(10)

export function normalizeLineWindow(value: unknown): number {
  // An absent/unset config value means "use the default" (10). Explicit 0 means
  // unlimited and must be preserved.
  if (value === null || value === undefined || value === '') {
    return 10
  }
  const n = typeof value === 'number' ? value : Number(value)
  if (!Number.isFinite(n)) {
    return 10
  }
  return Math.max(Math.trunc(n), 0)
}

export function setLineWindowFromConfig(value: unknown): void {
  $lineWindow.set(normalizeLineWindow(value))
}

/** CSS `max-height` for a panel that shows at most the configured number of rows.
 *  `0` means no clamp. Uses the app's conversation line-height variable so the
 *  window tracks the user's chat text scale. Pass a CSS line-height expression. */
export function lineWindowCss(lineWindow: number, lineHeightCss = 'var(--conversation-line-height)'): string {
  return lineWindow > 0 ? `calc(${lineWindow} * ${lineHeightCss})` : 'none'
}
