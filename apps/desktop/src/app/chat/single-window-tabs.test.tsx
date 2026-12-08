import { act, cleanup } from '@testing-library/react'
import fs from 'node:fs'
import path from 'node:path'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { registry } from '@/contrib/registry'
import {
  $activeTreeGroup,
  $layoutTree,
  declareDefaultTree,
  watchContributedPanes
} from '@/components/pane-shell/tree/store'
import { mergeStackedChatWindow, migratePersistedTree, normalize, type LayoutNode } from '@/components/pane-shell/tree/model'
import { $previewTabs, newBrowserTab } from '@/store/preview'
import { $selectedStoredSessionId } from '@/store/session'

import { watchPreviewTiles } from './preview-tile'

vi.mock('./right-rail/preview', () => ({ PreviewTilePane: () => null }))
vi.mock('./right-rail/preview-console-store', () => ({ forgetPreviewConsole: () => undefined }))

class ResizeObserverStub { disconnect() {} observe() {} unobserve() {} }
const REAL = path.join(__dirname, '..', '..', 'components', 'pane-shell', 'tree', '__fixtures__', 'stacked-chat-window.json')

beforeEach(() => { vi.stubGlobal('ResizeObserver', ResizeObserverStub); vi.stubGlobal('CSS', { ...globalThis.CSS, escape: (v: string) => v }) })
afterEach(() => { $activeTreeGroup.set(null); $layoutTree.set(null); $previewTabs.set([]); $selectedStoredSessionId.set(null); cleanup(); vi.unstubAllGlobals() })

function registerPanes() {
  for (const [id, placement] of [['sessions','left'],['workspace','main'],['review','right'],['files','right'],['terminal','bottom'],['hermes-bots:pane','right'],['hermes-bots:programming','right'],['hermes-bots:web','right'],['hermes-bots:routines','right'],['web','right']] as const)
    registry.register({ area: 'panes', id, title: id, data: { placement }, render: () => null })
  for (const sid of ['local-0f1a4ce364bb58dec0f2b6bb8ca61d66dd0bbf75f36368651ab45174bc1598a3','local-1f241ad1b44e2f12029cfd3306047e50de51b20fa168cbbfdc2cc31c174b2245'])
    registry.register({ area: 'panes', id: `session-tile:${sid}`, title: 'T', data: { placement: 'main' }, render: () => null })
}
function* walk(n: any): Generator<any> { yield n; if (n.type === 'split') for (const c of n.children) yield* walk(c) }

const isChatPane = (p: string) => p === 'workspace' || p.startsWith('session-tile:') || p.startsWith('preview-tile:')

/** End-to-end: boot with the REAL persisted split (exactly what the app does on
 *  load), then click the globe. The window must still be a SINGLE zone whose
 *  strip holds the conversation AND the new Browser tab — never a top/bottom
 *  split. Runs for every possible focus state at click time. */
for (const [label, activeGroup] of [
  ['boot: no group focused yet', null],
  ['focused on the session tile (the conversation)', 'g-mx4n9fm5-1j'],
  ['focused on the workspace', 'grp-main']
] as const) {
  it(`stays one window with tabs after opening a Browser — ${label}`, () => {
    registerPanes()

    const parsed = JSON.parse(fs.readFileSync(REAL, 'utf8')) as LayoutNode
    const booted = normalize(mergeStackedChatWindow(migratePersistedTree(parsed)))
    expect(booted).not.toBeNull()
    $layoutTree.set(booted)
    $selectedStoredSessionId.set('local-0f1a4ce364bb58dec0f2b6bb8ca61d66dd0bbf75f36368651ab45174bc1598a3')
    if (activeGroup) $activeTreeGroup.set(activeGroup)
    watchContributedPanes()
    watchPreviewTiles()

    let tabId = ''
    act(() => { tabId = newBrowserTab() })

    const after = $layoutTree.get()!
    const pane = `preview-tile:${tabId}`

    // ONE zone holds every chat pane (conversation + workspace + the new browser).
    const chatGroups = [...walk(after)].filter(n => n.type === 'group' && n.panes.some(isChatPane))
    expect(chatGroups).toHaveLength(1)
    expect(chatGroups[0].panes).toContain(pane)

    // No column split of two chat stacks exists anywhere.
    const chatColumns = [...walk(after)].filter(
      n => n.type === 'split' && n.orientation === 'column' && n.children.length === 2 &&
        n.children.every((c: any) => c.type === 'group' && c.panes.every(isChatPane))
    )
    expect(chatColumns).toHaveLength(0)
  })
}
