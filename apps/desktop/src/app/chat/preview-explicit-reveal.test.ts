/**
 * Regression: the first message in a NEW session must not yank focus onto a
 * pre-existing Browser tab.
 *
 * Every URL tab is workspace-visible (`isWorkspaceTab`), so a Browser tab
 * opened earlier is always in `$visiblePreviewTabs`. `openPreview` stamps an
 * explicit open so `watchPreviewTiles`'s `reveal()` fronts only that pane.
 * On the first send in a new session, `adoptDraftPreviewTabs` re-writes the
 * tab list, recomputes `$visiblePreviewTabs`, and (before the fix) re-fired
 * `reveal()` with the OLD stamp — fronting the Browser behind the just-sent
 * chat. The fix clears the stale stamp at the first send, where the new
 * session is created.
 *
 * Session switching must KEEP the stamp's behavior: A -> B -> A re-fronts A's
 * remembered Browser pane (covered by preview-tile-live-body.test.tsx).
 */

import { afterEach, beforeEach, expect, it, vi } from 'vitest'

vi.mock('./right-rail/preview', () => ({ PreviewTilePane: () => null }))
vi.mock('./right-rail/preview-console-store', () => ({ forgetPreviewConsole: () => undefined }))

const revealSpy = vi.fn<(paneId: string) => void>()

vi.mock('@/components/pane-shell/tree/store', async importOriginal => {
  const actual = await importOriginal<Record<string, unknown>>()

  return {
    ...actual,
    revealTreePane: (paneId: string) => {
      revealSpy(paneId)
      return (actual.revealTreePane as (paneId: string) => void)(paneId)
    }
  }
})

import { group } from '@/components/pane-shell/tree/model'
import { $layoutTree, declareDefaultTree, noteActiveTreeGroup, watchContributedPanes } from '@/components/pane-shell/tree/store'
import { registry } from '@/contrib/registry'
import { selectRightRailTab } from '@/store/layout'
import { $previewTabs, $visiblePreviewTabs, adoptDraftPreviewTabs, openPreview } from '@/store/preview'
import { $selectedStoredSessionId } from '@/store/session'
import { clearExplicitPreviewOpen, explicitPreviewOpenTabId, noteExplicitPreviewOpen } from '@/store/preview-explicit'
import { watchPreviewTiles } from './preview-tile'

const tabA = 'url:a' as const

beforeEach(() => {
  revealSpy.mockClear()
  clearExplicitPreviewOpen()
  noteActiveTreeGroup(null)
  $layoutTree.set(null)
  $previewTabs.set([])
  $selectedStoredSessionId.set(null)
  registry.register({
    area: 'panes',
    data: { placement: 'main', uncloseable: true },
    id: 'workspace',
    render: () => null,
    title: 'workspace'
  })
})

afterEach(() => {
  clearExplicitPreviewOpen()
  noteActiveTreeGroup(null)
  $layoutTree.set(null)
  $previewTabs.set([])
  $selectedStoredSessionId.set(null)
})

it('the first send in a new session clears the stale stamp and does not re-front the Browser', () => {
  declareDefaultTree(group(['workspace'], { active: 'workspace', id: 'grp-main' }))
  watchContributedPanes()
  watchPreviewTiles()

  // A Browser tab opened earlier in a previous session. Workspace-visible,
  // so it is present in every session's drawer.
  $previewTabs.set([{
    id: tabA,
    target: { kind: 'url', label: 'A', source: 'https://a.example', url: 'https://a.example' }
  }])
  expect($visiblePreviewTabs.get().map(tab => tab.id)).toContain(tabA)

  // The user explicitly opened that Browser tab at some point: the stamp is
  // still set. Focus is currently in the conversation (not the Browser).
  clearExplicitPreviewOpen()
  noteExplicitPreviewOpen(tabA)
  expect(explicitPreviewOpenTabId()).toBe(tabA)
  selectRightRailTab(null)
  revealSpy.mockClear()

  // First message in a fresh draft -> new session created -> draft tabs
  // adopted. This recomputes $visiblePreviewTabs, which used to re-fire
  // reveal() with the stale stamp and steal focus onto the Browser.
  adoptDraftPreviewTabs('sess-new')

  expect(explicitPreviewOpenTabId()).toBeNull()
  expect(revealSpy).not.toHaveBeenCalled()
})

it('a genuine explicit open still fronts its pane once', () => {
  declareDefaultTree(group(['workspace'], { active: 'workspace', id: 'grp-main' }))
  watchContributedPanes()
  watchPreviewTiles()

  openPreview({ kind: 'url', label: 'A', source: 'https://a.example', url: 'https://a.example' })
  const tabId = $previewTabs.get()[0]!.id

  expect(revealSpy).toHaveBeenCalledWith(`preview-tile:${tabId}`)
})
