import { useStore } from '@nanostores/react'
import { useCallback, useEffect, useRef, useState } from 'react'

import { hermesConfigKey } from '@/app/hooks/use-config-record'
import { Tip } from '@/components/ui/tooltip'
import { hostHas } from '@/lib/host-capabilities'
import { admitPreviewExternalUrl, PREVIEW_EXTERNAL_CHANNEL } from '@/lib/preview-external'
import { queryClient } from '@/lib/query-client'
import { cn } from '@/lib/utils'
import { recordBrowserAddress } from '@/store/browser-address-history'
import { $browserPads, closeInlineBrowserPad, type InlineBrowserPad } from '@/store/browser-pads'
import { openBrowserPadTab } from '@/store/preview'
import { $activeGatewayProfile } from '@/store/profile'

import { previewPartitionForProfile, previewProxyPartitionForProfile } from '../../../electron/preview-guest-throttle'

import { normalizePreviewAddress } from './right-rail/preview-browser-bar'

/** The slice of Electron's `<webview>` this pad drives. */
interface PadWebview extends HTMLElement {
  canGoBack?: () => boolean
  canGoForward?: () => boolean
  getTitle?: () => string
  getURL?: () => string
  goBack?: () => void
  goForward?: () => void
  loadURL?: (url: string) => Promise<void>
  reloadIgnoringCache?: () => void
}

const DEFAULT_HEIGHT = 960

function guestPage(webview: null | PadWebview | undefined, fallback: string): { title: string; url: string } {
  try {
    return { title: webview?.getTitle?.() ?? '', url: webview?.getURL?.() || fallback }
  } catch {
    // Electron refuses these before attach + dom-ready, and after removal.
    return { title: '', url: fallback }
  }
}

/**
 * One browser pad: a live Chromium guest (JavaScript, forms, cookies, history —
 * a real page, not a snapshot) inside the transcript, with the smallest address
 * bar that still makes it a browser.
 *
 * The guest is created ONCE per pad and steered with `loadURL`, so in-page
 * navigation keeps its JS state, cookies and scroll position instead of
 * rebuilding the document on every hop.
 */
function InlineBrowserPadView({ pad }: { pad: InlineBrowserPad }) {
  const profile = useStore($activeGatewayProfile)
  const config = queryClient.getQueryData<Record<string, unknown>>(hermesConfigKey())
  const configuredProxy = (config as { model_proxy?: { url?: unknown } } | null)?.model_proxy?.url
  const proxyUrl = typeof configuredProxy === 'string' ? configuredProxy.trim() : ''

  // A proxied pad must not start loading before its partition carries the
  // proxy rules — the guest begins its first request the moment it attaches.
  const partition = pad.proxy ? previewProxyPartitionForProfile(profile) : previewPartitionForProfile(profile)
  const [proxyReady, setProxyReady] = useState(!pad.proxy)

  const hostRef = useRef<HTMLDivElement | null>(null)
  const webviewRef = useRef<null | PadWebview>(null)
  const [url, setUrl] = useState(pad.url)
  const [title, setTitle] = useState('')
  const [draft, setDraft] = useState<null | string>(null)
  const [loading, setLoading] = useState(true)
  const [expanded, setExpanded] = useState(false)
  const [failure, setFailure] = useState<null | string>(null)
  const [history, setHistory] = useState({ back: false, forward: false })

  useEffect(() => {
    if (!pad.proxy) {
      return
    }

    let active = true

    void window.hermesDesktop
      ?.setPreviewTabProxy?.({ enabled: true, partition, proxyUrl })
      ?.then(() => {
        if (active) {
          setProxyReady(true)
        }
      })
      ?.catch(() => {
        // Rules could not be applied: still show the page, the failure surfaces
        // as a normal load error rather than a pad that never appears.
        if (active) {
          setProxyReady(true)
        }
      })

    return () => {
      active = false
    }
  }, [pad.proxy, partition, proxyUrl])

  const syncHistory = useCallback((webview: null | PadWebview | undefined) => {
    try {
      setHistory({ back: webview?.canGoBack?.() ?? false, forward: webview?.canGoForward?.() ?? false })
    } catch {
      // Same attach / dom-ready rule as guestPage.
    }
  }, [])

  // eslint-disable-next-line no-restricted-syntax -- legitimate non-atom ref write (see eslint rule comment)
  useEffect(() => {
    const host = hostRef.current

    if (!host || !proxyReady) {
      return
    }

    setUrl(pad.url)
    setTitle('')
    setFailure(null)
    setLoading(true)
    host.replaceChildren()

    if (!hostHas('webviewPreview')) {
      // A browser-hosted renderer has no `webview` tag; a plain iframe is the
      // only vessel it has (many sites refuse to frame).
      const frame = document.createElement('iframe')
      frame.className = 'size-full border-0 bg-white'
      frame.setAttribute('referrerpolicy', 'no-referrer')
      frame.setAttribute('src', pad.url)
      frame.addEventListener('load', () => setLoading(false))
      host.appendChild(frame)

      return () => frame.remove()
    }

    const webview = document.createElement('webview') as PadWebview
    webview.className = 'size-full flex-1 bg-white'
    webview.setAttribute('partition', partition)
    webview.setAttribute('src', pad.url)
    webview.setAttribute('webpreferences', 'contextIsolation=yes,nodeIntegration=no,sandbox=yes')
    // Same popup fix as PreviewPane: without `allowpopups` on the tag, a
    // `<form target=_blank>` / `window.open()` from the page is silently
    // dropped before Electron emits any event. main's guest
    // `setWindowOpenHandler` always denies the OS window and navigates an
    // admitted http(s) popup in this same tab (see installPreviewGuestPreload).
    webview.setAttribute('allowpopups', '')

    const note = () => {
      const page = guestPage(webview, url)

      setTitle(page.title)
      setUrl(page.url)
    }

    // A `target="_blank"` link inside the page is a departure — but a new
    // Browser TAB, not the OS browser (the guest preload forwards the click
    // here; admission is http(s)-only).
    const onGuestExternal = (event: Event) => {
      const detail = event as Event & { args?: unknown[]; channel?: string }

      if (detail.channel !== PREVIEW_EXTERNAL_CHANNEL) {
        return
      }

      const target = String(detail.args?.[0] ?? '')

      if (admitPreviewExternalUrl(target)) {
        // A link clicked inside a proxied pad must not silently exit the proxy:
        // the tab it opens inherits the pad's route.
        openBrowserPadTab(target, pad.proxy)
        closeInlineBrowserPad(pad.id)
      }
    }

    const onNavigate = (event: Event) => {
      const detail = event as Event & { url?: string }

      if (detail.url) {
        setFailure(null)
        setUrl(detail.url)
      }

      note()
      syncHistory(webview)
    }

    const onFail = (event: Event) => {
      const detail = event as Event & { errorCode?: number; errorDescription?: string; isMainFrame?: boolean; validatedURL?: string }

      if (detail.isMainFrame === false || detail.errorCode === -3) {
        return
      }

      setLoading(false)
      setFailure(detail.errorDescription || detail.validatedURL || 'Failed to load')
    }

    const onStart = () => setLoading(true)

    const onStop = () => {
      setLoading(false)
      note()
      syncHistory(webview)
    }

    webview.addEventListener('did-start-loading', onStart)
    webview.addEventListener('did-stop-loading', onStop)
    webview.addEventListener('did-navigate', onNavigate)
    webview.addEventListener('did-navigate-in-page', onNavigate)
    webview.addEventListener('did-fail-load', onFail)
    webview.addEventListener('page-title-updated', note)
    webview.addEventListener('ipc-message', onGuestExternal)

    host.appendChild(webview)
    webviewRef.current = webview

    return () => {
      if (webviewRef.current === webview) {
        webviewRef.current = null
      }

      webview.removeEventListener('did-start-loading', onStart)
      webview.removeEventListener('did-stop-loading', onStop)
      webview.removeEventListener('did-navigate', onNavigate)
      webview.removeEventListener('did-navigate-in-page', onNavigate)
      webview.removeEventListener('did-fail-load', onFail)
      webview.removeEventListener('page-title-updated', note)
      webview.removeEventListener('ipc-message', onGuestExternal)
      webview.remove()
    }
    // `url` is intentionally absent: the guest is steered, not rebuilt.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pad.id, pad.url, partition, proxyReady, syncHistory])

  const navigate = useCallback(
    (raw: string) => {
      const address = normalizePreviewAddress(raw)

      if (!address) {
        return
      }

      setFailure(null)
      setLoading(true)
      setDraft(null)
      recordBrowserAddress(address)
      void webviewRef.current?.loadURL?.(address)
    },
    []
  )

  const close = useCallback(() => closeInlineBrowserPad(pad.id), [pad.id])

  const popOut = useCallback(() => {
    openBrowserPadTab(url, pad.proxy)
    closeInlineBrowserPad(pad.id)
  }, [pad.id, pad.proxy, url])

  const shown = draft ?? url
  const label = title.trim() || url

  return (
    <div
      className="overflow-hidden rounded-lg border border-border/70 bg-background shadow-sm"
      data-slot="inline-browser-pad"
      data-url={url}
    >
      <div className="flex items-center gap-1 border-b border-border/60 bg-(--composer-fill) px-1.5 py-1">
        <Tip label="Back">
          <button
            aria-label="Back"
            className="grid size-6 place-items-center rounded-sm text-muted-foreground transition-colors hover:bg-(--chrome-action-hover) hover:text-foreground disabled:opacity-40"
            disabled={!history.back}
            onClick={() => webviewRef.current?.goBack?.()}
            type="button"
          >
            ‹
          </button>
        </Tip>
        <Tip label="Forward">
          <button
            aria-label="Forward"
            className="grid size-6 place-items-center rounded-sm text-muted-foreground transition-colors hover:bg-(--chrome-action-hover) hover:text-foreground disabled:opacity-40"
            disabled={!history.forward}
            onClick={() => webviewRef.current?.goForward?.()}
            type="button"
          >
            ›
          </button>
        </Tip>
        <Tip label={loading ? 'Loading…' : 'Reload'}>
          <button
            aria-label="Reload"
            className="grid size-6 place-items-center rounded-sm text-muted-foreground transition-colors hover:bg-(--chrome-action-hover) hover:text-foreground"
            onClick={() => {
              setFailure(null)
              setLoading(true)
              webviewRef.current?.reloadIgnoringCache?.()
            }}
            type="button"
          >
            ⟳
          </button>
        </Tip>

        <input
          aria-label="Address"
          className="min-w-0 flex-1 rounded-sm border border-transparent bg-transparent px-1.5 py-0.5 font-mono text-[0.6875rem] text-muted-foreground outline-none transition-colors hover:border-border/60 focus:border-border focus:text-foreground"
          onChange={event => setDraft(event.target.value)}
          onKeyDown={event => {
            if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
              event.preventDefault()
              navigate(draft ?? url)
            }

            if (event.key === 'Escape') {
              setDraft(null)
            }
          }}
          spellCheck={false}
          value={shown}
        />

        <Tip label={expanded ? 'Collapse' : 'Expand'}>
          <button
            aria-label={expanded ? 'Collapse' : 'Expand'}
            className="grid size-6 place-items-center rounded-sm text-muted-foreground transition-colors hover:bg-(--chrome-action-hover) hover:text-foreground"
            onClick={() => setExpanded(value => !value)}
            type="button"
          >
            {expanded ? '⤡' : '⤢'}
          </button>
        </Tip>
        <Tip label="Open in a new tab">
          <button
            aria-label="Open in a new tab"
            className="grid size-6 place-items-center rounded-sm text-muted-foreground transition-colors hover:bg-(--chrome-action-hover) hover:text-foreground"
            onClick={popOut}
            type="button"
          >
            ⇱
          </button>
        </Tip>
        <Tip label="Close">
          <button
            aria-label="Close"
            className="grid size-6 place-items-center rounded-sm text-muted-foreground transition-colors hover:bg-(--chrome-action-hover) hover:text-foreground"
            onClick={close}
            type="button"
          >
            ✕
          </button>
        </Tip>
      </div>

      <div
        className={cn('relative w-full overflow-hidden bg-white', expanded ? 'h-[min(1400px,94vh)]' : 'h-[960px]')}
        ref={hostRef}
        style={expanded ? undefined : { height: DEFAULT_HEIGHT }}
      />

      {failure && (
        <div className="border-t border-border/60 px-2 py-1 text-[0.6875rem] text-muted-foreground">
          {failure} — <span className="font-mono">{url}</span>
        </div>
      )}

      <div className="truncate border-t border-border/60 px-2 py-1 text-[0.6875rem] text-muted-foreground/80">{label}</div>
    </div>
  )
}

/** Every pad that belongs to the conversation on screen, rendered in the
 *  transcript under the messages. */
export function InlineBrowserPads({ sessionKey }: { sessionKey?: null | string }) {
  const pads = useStore($browserPads)
  const key = sessionKey ?? 'new'
  const mine = pads.filter(pad => pad.chatKey === key)

  if (mine.length === 0) {
    return null
  }

  return (
    <div className="flex shrink-0 flex-col gap-2" data-slot="inline-browser-pads">
      {mine.map(pad => (
        <InlineBrowserPadView key={pad.id} pad={pad} />
      ))}
    </div>
  )
}
