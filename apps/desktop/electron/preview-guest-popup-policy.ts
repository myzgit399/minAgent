/**
 * Popup policy for the preview pane's `<webview>` guests.
 *
 * Root cause of "clicks do nothing" in the in-app browser: a `<webview>`
 * without `allowpopups` silently drops EVERY page-initiated popup — an
 * `<a target="_blank">`, a `<form target="_blank">` (Taobao's search box),
 * and a JS `window.open()` all vanish before Electron emits any event. We
 * verified this against the bundled Electron 44.10.2: with `allowpopups`
 * absent the guest's `setWindowOpenHandler` never fires; with it present all
 * three popup forms reach the handler.
 *
 * Enabling `allowpopups` does NOT weaken GHSA-9f4c-93c8-jc8g / CVE-2026-70608:
 * the guest gets its OWN `setWindowOpenHandler` that always returns
 * `{ action: 'deny' }`, so no OS `BrowserWindow` is ever created from a
 * guest popup. The ONLY thing the handler does is decide where an admitted
 * (http/https) URL is surfaced: in the same guest tab, so a click that used
 * to be a dead popup now navigates the page in place. Disallowed schemes
 * stay completely inert.
 *
 * This logic is kept pure (no Electron import) so the decision is unit
 * testable; main.ts wires `loadURL` through a tiny adapter.
 */

export interface PreviewPopupRequest {
  url: string
}

export type PreviewPopupDecision =
  /** Admit the URL: navigate the current guest to it (no OS window). */
  | { action: 'navigate-in-place'; url: string }
  /** Drop the popup entirely. */
  | { action: 'deny' }

/**
 * Decide what a preview-guest popup does. Only http(s) are admitted — the
 * same web-only scheme set as `admitPreviewExternalUrl` on the renderer
 * side. `file:`, `javascript:`, `data:` and malformed URLs stay denied so an
 * untrusted page can never reach a local-file opener through this path.
 *
 * The decision is ALWAYS paired with `{ action: 'deny' }` at the Electron
 * boundary; this 'navigate-in-place' verdict only drives `webContents.loadURL`.
 */
export function decidePreviewPopup(request: PreviewPopupRequest): PreviewPopupDecision {
  const raw = typeof request?.url === 'string' ? request.url.trim() : ''

  if (!raw) {
    return { action: 'deny' }
  }

  try {
    const { protocol } = new URL(raw)

    if (protocol === 'https:' || protocol === 'http:') {
      return { action: 'navigate-in-place', url: raw }
    }
  } catch {
    // Malformed URL: no navigation.
  }

  return { action: 'deny' }
}
