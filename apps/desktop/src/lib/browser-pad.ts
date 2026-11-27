/**
 * Browser-pad slash addresses — `/example.com:8080` typed in the composer opens
 * that site in an in-app Browser tab (the "pad") beside the chat instead of
 * running a slash command.
 *
 * The pad is a real Chromium guest (`<webview>`), so the page runs its own
 * JavaScript, forms, cookies, links and history exactly as it would in a
 * browser tab. `-p` (or `--proxy`) anywhere in the invocation routes that pad
 * through the profile's configured `model_proxy.url` — the same proxy minAgent
 * uses for model traffic — so every subsequent request in the pad exits there.
 */

export interface BrowserPadCommand {
  /** Open in a Browser TAB instead of the in-conversation pad (`-n`). */
  newTab: boolean
  /** Route this pad through the configured proxy (`-p`). */
  proxy: boolean
  /** Fully-qualified http(s) URL the pad should open. */
  url: string
}

/** Flags a pad invocation may carry, by the property they set. */
const PAD_FLAGS: Record<string, 'newTab' | 'proxy'> = {
  '-n': 'newTab',
  '-p': 'proxy',
  '--new-tab': 'newTab',
  '--proxy': 'proxy'
}

const HOST_LABEL = '[a-z0-9](?:[a-z0-9-]*[a-z0-9])?'
const HOSTNAME_RE = new RegExp(`^(?:${HOST_LABEL}\\.)*${HOST_LABEL}$`, 'i')
const IPV4_RE = /^\d{1,3}(?:\.\d{1,3}){3}$/
const IPV6_RE = /^\[[0-9a-f:.]+\]$/i

/** `scheme://host[:port][/path][?query][#hash]`, with the scheme optional.
 *  The host character class excludes `:` so a port can never be read as part
 *  of a name, and excludes whitespace so a multi-word line never matches. */
const ADDRESS_RE = /^(?:([a-z][a-z0-9+.-]*):\/\/)?(\[[^\]]+\]|[^\s/?#:]+)(?::(\d{1,5}))?([/?#][^\s]*)?$/i

/** Bare addresses have no scheme to obey. A LAN IP, `localhost`, or an explicit
 *  port (`:8080`, `:2888`) is almost always a plain-HTTP service; a naked
 *  domain is almost always HTTPS. An explicit scheme always wins. */
function defaultScheme(host: string, hasPort: boolean): 'http' | 'https' {
  const loopback = host === 'localhost' || host === '0.0.0.0' || host === '127.0.0.1' || host === '[::1]'

  return IPV4_RE.test(host) || IPV6_RE.test(host) || loopback || hasPort ? 'http' : 'https'
}

function parseAddress(address: string): { url: string } | null {
  const match = ADDRESS_RE.exec(address)

  if (!match) {
    return null
  }

  const [, rawScheme, rawHost, port, rest = ''] = match

  if (!rawHost) {
    return null
  }

  // Only web pages. `javascript:`, `data:`, `file:` and friends are not
  // addresses a pad slash may open (matching the Browser bar's own refusal).
  if (rawScheme && !/^https?$/i.test(rawScheme)) {
    return null
  }

  if (port && (Number(port) < 1 || Number(port) > 65535)) {
    return null
  }

  const bracketed = rawHost.startsWith('[')

  if (bracketed ? !IPV6_RE.test(rawHost) : !HOSTNAME_RE.test(rawHost)) {
    return null
  }

  const host = rawHost.toLowerCase()
  // A single bare label (`/help`, `/new`, `/model`) is a slash COMMAND, never
  // an address. A dot, a port, `localhost`, or an IP literal is what makes it
  // an address.
  const addressable = bracketed || IPV4_RE.test(host) || host === 'localhost' || host.includes('.') || Boolean(port)

  if (!addressable) {
    return null
  }

  const scheme = rawScheme?.toLowerCase() ?? defaultScheme(host, Boolean(port))

  return { url: `${scheme}://${host}${port ? `:${port}` : ''}${rest}` }
}

/**
 * Parse a composer line as a browser-pad address. Returns null for anything
 * that is still an ordinary slash command (`/help`), ordinary prose, or an
 * address this app refuses to open.
 *
 * Accepted shapes: `/example.com`, `/example.com:8080`, `/192.168.0.102:2888`,
 * `/[::1]:5173`, `/https://example.com/path?q=1`, each optionally with a
 * leading or trailing `-p` / `--proxy`.
 */
export function parseBrowserPadCommand(command: string): BrowserPadCommand | null {
  const trimmed = command.trim()

  if (!trimmed.startsWith('/')) {
    return null
  }

  const tokens = trimmed.replace(/^\/+/, '').split(/\s+/).filter(Boolean)
  const flagOf = (token: string) => PAD_FLAGS[token.toLowerCase()]

  // One address, optionally plus flags (`-p`, `-n`). Anything else is not an
  // invocation.
  if (tokens.length === 0 || tokens.length > 3) {
    return null
  }

  const address = tokens.find(token => !flagOf(token))
  const flags = tokens.filter(token => flagOf(token)).map(token => flagOf(token)!)

  // Every token must be the address or a flag, and a flag may not repeat.
  if (!address || flags.length !== tokens.length - 1 || new Set(flags).size !== flags.length) {
    return null
  }

  const parsed = parseAddress(address)

  return parsed ? { newTab: flags.includes('newTab'), proxy: flags.includes('proxy'), url: parsed.url } : null
}

/** True when `text` is a browser-pad invocation — used by the composer to route
 *  it down the slash path even though a URL with a path (`/example.com/x`) does
 *  not match the shared slash-command regex. */
export function isBrowserPadSlashText(text: string): boolean {
  return parseBrowserPadCommand(text) !== null
}
