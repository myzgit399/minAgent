// @vitest-environment node
import { describe, expect, it } from 'vitest'

import { decidePreviewPopup } from './preview-guest-popup-policy'

describe('decidePreviewPopup', () => {
  it('admits an http(s) popup for in-place navigation', () => {
    expect(decidePreviewPopup({ url: 'https://s.taobao.com/search?q=phone' })).toEqual({
      action: 'navigate-in-place',
      url: 'https://s.taobao.com/search?q=phone'
    })
    expect(decidePreviewPopup({ url: 'http://example.com/x' })).toEqual({
      action: 'navigate-in-place',
      url: 'http://example.com/x'
    })
  })

  it('trims surrounding whitespace before deciding', () => {
    expect(decidePreviewPopup({ url: '  https://example.com/  ' })).toEqual({
      action: 'navigate-in-place',
      url: 'https://example.com/'
    })
  })

  it('denies non-web schemes an untrusted guest could try to reach', () => {
    for (const url of [
      'file:///C:/Windows/win.ini',
      'javascript:alert(1)',
      'data:text/html,<script>alert(1)</script>',
      'hermes://internal',
      'chrome://settings',
      'about:blank'
    ]) {
      expect(decidePreviewPopup({ url })).toEqual({ action: 'deny' })
    }
  })

  it('denies malformed, empty and non-string URLs', () => {
    expect(decidePreviewPopup({ url: 'not a url' })).toEqual({ action: 'deny' })
    expect(decidePreviewPopup({ url: '' })).toEqual({ action: 'deny' })
    expect(decidePreviewPopup({ url: '   ' })).toEqual({ action: 'deny' })
    expect(decidePreviewPopup({ url: undefined as unknown as string })).toEqual({ action: 'deny' })
  })
})
