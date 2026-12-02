import fs from 'node:fs'
import path from 'node:path'
import { describe, expect, it } from 'vitest'

import { mergeStackedChatWindow, migratePersistedTree, normalize, type LayoutNode } from './model'

const REAL = path.join(__dirname, '__fixtures__', 'stacked-chat-window.json')

/** The exact boot-time transform: schema migration, the one-time stacked-window
 *  heal, then canonicalisation. */
function boot(parsed: LayoutNode): LayoutNode {
  const out = normalize(mergeStackedChatWindow(migratePersistedTree(parsed)))

  if (!out) {
    throw new Error('normalize returned null')
  }

  return out
}

function* walk(n: LayoutNode): Generator<LayoutNode> {
  yield n
  if (n.type === 'split') for (const c of n.children) yield* walk(c)
}

const isChatPane = (p: string) => p === 'workspace' || p.startsWith('session-tile:') || p.startsWith('preview-tile:')

describe('mergeStackedChatWindow: single window + tabs', () => {
  it('merges the REAL persisted top/bottom chat split into ONE group of tabs', () => {
    const parsed = JSON.parse(fs.readFileSync(REAL, 'utf8')) as LayoutNode
    const out = boot(parsed)

    // No column split of two pure-chat stacks remains.
    const chatColumns = [...walk(out)].filter(
      n => n.type === 'split' && n.orientation === 'column' &&
        n.children.length === 2 &&
        n.children.every(c => c.type === 'group' && c.panes.every(isChatPane))
    )
    expect(chatColumns).toHaveLength(0)

    // Every chat pane now lives in ONE group (a single tab strip).
    const chatPanes = ['workspace', 'session-tile:local-0f1a4ce364bb58dec0f2b6bb8ca61d66dd0bbf75f36368651ab45174bc1598a3']
    const groupsHoldingChat = [...walk(out)].filter(
      n => n.type === 'group' && n.panes.some(p => p === 'workspace' || p.startsWith('session-tile:'))
    )
    expect(groupsHoldingChat).toHaveLength(1)
    expect(groupsHoldingChat[0].type === 'group' && groupsHoldingChat[0].panes).toEqual(
      expect.arrayContaining(chatPanes)
    )
  })

  it('leaves a deliberate horizontal split of two files untouched', () => {
    const tree: LayoutNode = {
      type: 'split',
      id: 's',
      orientation: 'row',
      weights: [1, 1],
      children: [
        { type: 'group', id: 'g1', panes: ['preview-tile:file:a'], active: 'preview-tile:file:a' },
        { type: 'group', id: 'g2', panes: ['preview-tile:file:b'], active: 'preview-tile:file:b' }
      ]
    }
    expect(mergeStackedChatWindow(tree)).toEqual(tree)
  })

  it('leaves a vertical split of two session tiles untouched (no workspace)', () => {
    const tree: LayoutNode = {
      type: 'split',
      id: 's',
      orientation: 'column',
      weights: [1, 1],
      children: [
        { type: 'group', id: 'g1', panes: ['session-tile:a'], active: 'session-tile:a' },
        { type: 'group', id: 'g2', panes: ['session-tile:b'], active: 'session-tile:b' }
      ]
    }
    expect(mergeStackedChatWindow(tree)).toEqual(tree)
  })

  it('leaves a column split that includes chrome (a file tree) untouched', () => {
    const tree: LayoutNode = {
      type: 'split',
      id: 's',
      orientation: 'column',
      weights: [1, 1],
      children: [
        { type: 'group', id: 'g1', panes: ['workspace'], active: 'workspace' },
        { type: 'group', id: 'g2', panes: ['terminal'], active: 'terminal' }
      ]
    }
    expect(mergeStackedChatWindow(tree)).toEqual(tree)
  })
})
