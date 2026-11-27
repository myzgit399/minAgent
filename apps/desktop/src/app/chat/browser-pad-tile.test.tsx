import { act, cleanup, render } from '@testing-library/react'
import { createElement } from 'react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { group } from '@/components/pane-shell/tree/model'
import { LayoutTreeRoot } from '@/components/pane-shell/tree/renderer'
import { $layoutTree, declareDefaultTree, watchContributedPanes } from '@/components/pane-shell/tree/store'
import { registry } from '@/contrib/registry'
import { $rightRailActiveTabId } from '@/store/layout'
import { openBrowserPadTab } from '@/store/preview'
import { $selectedStoredSessionId } from '@/store/session'
import { stubMenuDomApis } from '@/test/jsdom'

import { watchPreviewTiles } from './preview-tile'

// A browser-pad slash must actually SHOW the page: the pane has to be docked
// AND fronted in its zone. Docking alone leaves the pad invisible — the
// reported "/www.baidu.com shows nothing" bug — because the zone keeps its
// previous active tab (the conversation) in front.

class LiveGuest extends HTMLElement {}

if (!customElements.get('preview-live-guest')) {
  customElements.define('preview-live-guest', LiveGuest)
}

vi.mock('./right-rail/preview', () => ({
  PreviewTilePane: ({ tabId }: { tabId: string }) => createElement('preview-live-guest', { 'data-tab': tabId })
}))

vi.mock('./right-rail/preview-console-store', () => ({ forgetPreviewConsole: () => undefined }))

class ResizeObserverStub {
  disconnect() {}
  observe() {}
  unobserve() {}
}

beforeEach(() => {
  vi.stubGlobal('ResizeObserver', ResizeObserverStub)
  vi.stubGlobal('CSS', { ...globalThis.CSS, escape: (value: string) => value })
  stubMenuDomApis()
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

it('fronts the pad pane in its zone so the page is on screen', () => {
  registry.register({
    area: 'panes',
    data: { placement: 'main', uncloseable: true },
    id: 'workspace',
    render: () => null,
    title: 'workspace'
  })
  declareDefaultTree(group(['workspace'], { active: 'workspace', id: 'grp-main' }))
  watchContributedPanes()
  watchPreviewTiles()

  $selectedStoredSessionId.set('sess-pad-a')

  let tabId = ''

  act(() => {
    tabId = openBrowserPadTab('https://www.baidu.com')
  })

  const { container } = render(createElement(LayoutTreeRoot))

  // Docked…
  expect($rightRailActiveTabId.get()).toBe(tabId)
  expect(container.querySelector(`preview-live-guest[data-tab="${tabId}"]`)).not.toBeNull()
  // …and FRONTED: the zone's active pane is the pad, not the conversation.
  expect($layoutTree.get()).toMatchObject({ active: `preview-tile:${tabId}` })
})
