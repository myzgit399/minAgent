import { act, cleanup } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { group, split } from '@/components/pane-shell/tree/model'
import { $activeTreeGroup, $layoutTree, watchContributedPanes } from '@/components/pane-shell/tree/store'
import { registry } from '@/contrib/registry'
import { $previewTabs, newBrowserTab } from '@/store/preview'
import { $selectedStoredSessionId } from '@/store/session'
import { stubMenuDomApis } from '@/test/jsdom'

import { watchPreviewTiles } from './preview-tile'

vi.mock('./right-rail/preview', () => ({ PreviewTilePane: () => null }))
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
  $activeTreeGroup.set(null)
  $layoutTree.set(null)
  $previewTabs.set([])
  $selectedStoredSessionId.set(null)
  cleanup()
  vi.unstubAllGlobals()
})

function registerPanes() {
  for (const [id, placement] of [
    ['sessions', 'left'],
    ['workspace', 'main'],
    ['review', 'right'],
    ['files', 'right'],
    ['terminal', 'bottom']
  ] as const) {
    registry.register({ area: 'panes', id, title: id, data: { placement }, render: () => null })
  }
  // A session tile: another conversation surface, `placement: 'main'` like workspace.
  registry.register({ area: 'panes', id: 'session-tile:sess-b', title: 'B', data: { placement: 'main' }, render: () => null })
}

/** The group (recursively) that holds `paneId`, or null. */
function groupHolding(node: any, paneId: string): any {
  if (!node) {
    return null
  }

  if (node.type === 'group') {
    return node.panes.includes(paneId) ? node : null
  }

  for (const child of node.children) {
    const hit = groupHolding(child, paneId)

    if (hit) {
      return hit
    }
  }

  return null
}

// The reported bug: clicking the globe "+" put the new Browser in the window's
// BOTTOM half (sharing the `workspace` zone there) instead of beside the
// conversation the user was actually looking at. Root cause: browser tabs
// hard-coded `anchor: 'workspace'`; when the visible chat is a session tile and
// `workspace` lives in another zone, the browser lands with `workspace`.
it('opens a new Browser tab beside the focused conversation (a session tile), not in the workspace zone', () => {
  registerPanes()

  // Layout: the user chats in a session tile in the TOP row; the `workspace`
  // pane sits in a separate BOTTOM row (its own zone). This is the arrangement
  // from the screenshot where the browser appeared below.
  const persisted = split(
    'column',
    [
      split('row', [group(['sessions'], { id: 'grp-sessions' }), group(['session-tile:sess-b'], { id: 'grp-top', active: 'session-tile:sess-b' })], [1, 3.4]),
      split('row', [group(['workspace'], { id: 'grp-main' }), group(['review', 'files', 'terminal'], { id: 'grp-rail' })], [3, 1])
    ],
    [3, 1],
    'spl-root'
  )

  $layoutTree.set(persisted)
  $selectedStoredSessionId.set('sess-b')
  $activeTreeGroup.set('grp-top')
  watchContributedPanes()
  watchPreviewTiles()

  let tabId = ''
  act(() => {
    tabId = newBrowserTab()
  })

  const paneId = `preview-tile:${tabId}`
  const tree = $layoutTree.get()!
  const host = groupHolding(tree, paneId)

  expect(host).not.toBeNull()
  // Docked with the conversation the user is chatting in — a tab of the TOP
  // group — NOT in the bottom group that holds `workspace`.
  expect(host.panes).toContain('session-tile:sess-b')
  expect(groupHolding(tree, 'workspace')!.id).not.toBe(host.id)
})

it('still docks beside the primary workspace when the user is chatting there', () => {
  registerPanes()

  const persisted = split(
    'row',
    [
      group(['sessions'], { id: 'grp-sessions' }),
      group(['workspace'], { id: 'grp-main', active: 'workspace' }),
      group(['review', 'files', 'terminal'], { id: 'grp-rail' })
    ],
    [1, 3.4, 1.25],
    'spl-root'
  )

  $layoutTree.set(persisted)
  $selectedStoredSessionId.set('sess-a')
  $activeTreeGroup.set('grp-main')
  watchContributedPanes()
  watchPreviewTiles()

  let tabId = ''
  act(() => {
    tabId = newBrowserTab()
  })

  const host = groupHolding($layoutTree.get()!, `preview-tile:${tabId}`)

  expect(host).not.toBeNull()
  expect(host.panes).toContain('workspace')
})
