import { randomUuid } from '@hermes/shared'
import { atom } from 'nanostores'

/**
 * INLINE BROWSER PADS — a real Chromium guest rendered inside the conversation
 * itself, the default for the `/example.com:8080` slash.
 *
 * A pad is deliberately NOT a preview tab: it never docks into the layout
 * tree, never joins the Browser tab strip, and never touches the preview
 * cookie jar's tab bookkeeping. It is a transcript row scoped to the
 * conversation on screen, so switching chats swaps the pads with the messages
 * they belong beside.
 *
 * `chatKey` is the SAME key the transcript renders under
 * (`selectedSessionId || activeSessionId || route || 'new'`), mirrored here by
 * the chat shell so the composer and the transcript agree on which
 * conversation a pad belongs to.
 */

export interface InlineBrowserPad {
  /** Route this pad through the profile's configured `model_proxy.url`. */
  proxy: boolean
  /** The conversation whose transcript renders this pad. */
  chatKey: string
  /** `pad:<uuid>` — stable across re-renders, never persisted. */
  id: string
  url: string
}

/** Every open pad, across conversations. The transcript filters by `chatKey`. */
export const $browserPads = atom<InlineBrowserPad[]>([])

/** The conversation on screen, as the chat shell names it. Kept in sync by
 *  `app/chat/index.tsx` so a slash opened from the composer lands in the chat
 *  the user is looking at. */
export const $activeChatKey = atom<string>('new')

/** Open a pad in the chat on screen and return its id. */
export function openInlineBrowserPad(url: string, options: { chatKey?: string; proxy?: boolean } = {}): string {
  const id = `pad:${randomUuid()}`

  $browserPads.set([
    ...$browserPads.get(),
    {
      chatKey: options.chatKey ?? $activeChatKey.get(),
      id,
      proxy: Boolean(options.proxy),
      url
    }
  ])

  return id
}

/** Close one pad. Its guest is destroyed with the element. */
export function closeInlineBrowserPad(id: string): void {
  $browserPads.set($browserPads.get().filter(pad => pad.id !== id))
}

/** The pads a transcript should render, in open order (oldest first). */
export function padsForChat(chatKey: null | string | undefined): InlineBrowserPad[] {
  const key = chatKey ?? 'new'

  return $browserPads.get().filter(pad => pad.chatKey === key)
}
