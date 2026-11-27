import { describe, expect, it } from 'vitest'

import { isBrowserPadSlashText, parseBrowserPadCommand } from './browser-pad'

describe('parseBrowserPadCommand', () => {
  it('opens a bare domain over https, in the conversation by default', () => {
    expect(parseBrowserPadCommand('/example.com')).toEqual({ newTab: false, proxy: false, url: 'https://example.com' })
  })

  it('opens a domain with a port over http', () => {
    expect(parseBrowserPadCommand('/example.com:8080')).toEqual({
      newTab: false,
      proxy: false,
      url: 'http://example.com:8080'
    })
  })

  it('opens a LAN IP and port over http', () => {
    expect(parseBrowserPadCommand('/192.168.0.102:2888')).toEqual({
      newTab: false,
      proxy: false,
      url: 'http://192.168.0.102:2888'
    })
  })

  it('opens localhost over http', () => {
    expect(parseBrowserPadCommand('/localhost:5173/app')).toEqual({
      newTab: false,
      proxy: false,
      url: 'http://localhost:5173/app'
    })
  })

  it('keeps an explicit scheme, path and query', () => {
    expect(parseBrowserPadCommand('/https://example.com/path?q=1#top')).toEqual({
      newTab: false,
      proxy: false,
      url: 'https://example.com/path?q=1#top'
    })
    expect(parseBrowserPadCommand('/http://example.com/x')).toEqual({
      newTab: false,
      proxy: false,
      url: 'http://example.com/x'
    })
  })

  it('opens a bracketed IPv6 address', () => {
    expect(parseBrowserPadCommand('/[::1]:8080')).toEqual({ newTab: false, proxy: false, url: 'http://[::1]:8080' })
  })

  it('routes through the proxy when -p is present, before or after the address', () => {
    expect(parseBrowserPadCommand('/example.com:8080 -p')).toEqual({
      newTab: false,
      proxy: true,
      url: 'http://example.com:8080'
    })
    expect(parseBrowserPadCommand('/-p example.com:8080')).toEqual({
      newTab: false,
      proxy: true,
      url: 'http://example.com:8080'
    })
    expect(parseBrowserPadCommand('/--proxy 10.0.0.2')).toEqual({ newTab: false, proxy: true, url: 'http://10.0.0.2' })
  })

  it('opens in a Browser tab when -n is present', () => {
    expect(parseBrowserPadCommand('/example.com -n')).toEqual({ newTab: true, proxy: false, url: 'https://example.com' })
    expect(parseBrowserPadCommand('/-n example.com:8080')).toEqual({
      newTab: true,
      proxy: false,
      url: 'http://example.com:8080'
    })
    expect(parseBrowserPadCommand('/--new-tab example.com')).toEqual({
      newTab: true,
      proxy: false,
      url: 'https://example.com'
    })
  })

  it('combines -n and -p', () => {
    expect(parseBrowserPadCommand('/example.com:8080 -n -p')).toEqual({
      newTab: true,
      proxy: true,
      url: 'http://example.com:8080'
    })
  })

  it('normalizes the host case', () => {
    expect(parseBrowserPadCommand('/Example.COM:8080')).toEqual({
      newTab: false,
      proxy: false,
      url: 'http://example.com:8080'
    })
  })

  it('leaves ordinary slash commands alone', () => {
    for (const text of ['/help', '/new', '/model', '/goal ship it', '/usr/local', '/foo:bar', '/', '/   ']) {
      expect(parseBrowserPadCommand(text)).toBeNull()
    }
  })

  it('rejects schemes a pad may not open', () => {
    expect(parseBrowserPadCommand('/javascript://example.com%0Aalert(1)')).toBeNull()
    expect(parseBrowserPadCommand('/file:///etc/passwd')).toBeNull()
    expect(parseBrowserPadCommand('/data://text/html,<b>x</b>')).toBeNull()
  })

  it('rejects out-of-range ports and junk', () => {
    expect(parseBrowserPadCommand('/example.com:99999')).toBeNull()
    expect(parseBrowserPadCommand('/example.com:0')).toBeNull()
    expect(parseBrowserPadCommand('/http://')).toBeNull()
    expect(parseBrowserPadCommand('/not a address')).toBeNull()
  })

  it('rejects prose that merely starts with a slash, and repeated flags', () => {
    expect(parseBrowserPadCommand('/example.com is down, check it')).toBeNull()
    expect(parseBrowserPadCommand('/example.com -p -p')).toBeNull()
    expect(parseBrowserPadCommand('/example.com -n -p -p')).toBeNull()
  })
})

describe('isBrowserPadSlashText', () => {
  it('recognizes addresses the shared slash regex would call prose', () => {
    expect(isBrowserPadSlashText('/example.com/path')).toBe(true)
    expect(isBrowserPadSlashText('/https://example.com')).toBe(true)
    expect(isBrowserPadSlashText('/example.com:8080 -p')).toBe(true)
    expect(isBrowserPadSlashText('/example.com -n')).toBe(true)
  })

  it('does not claim ordinary text', () => {
    expect(isBrowserPadSlashText('what is this?')).toBe(false)
    expect(isBrowserPadSlashText('/help')).toBe(false)
    expect(isBrowserPadSlashText('/usr/local')).toBe(false)
  })
})
