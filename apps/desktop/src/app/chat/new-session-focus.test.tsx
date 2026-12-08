import { act, cleanup, renderHook } from '@testing-library/react'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

import { paneMirror } from '@/app/chat/pane-mirror'
import { useSessionActions } from '@/app/session/hooks/use-session-actions'
import type { ClientSessionState } from '@/app/types'
import * as model from '@/components/pane-shell/tree/model'
import * as tree from '@/components/pane-shell/tree/store'
import { registry } from '@/contrib/registry'
import type { DesktopProfileRoute } from '@/global'
import { createClientSessionState } from '@/lib/chat-runtime'
import { clearSessionDraft, freshDraftScope } from '@/store/composer'
import { $defaultProfileRoute, setDefaultProfile } from '@/store/default-profile'
import { requestGatewayForAgent } from '@/store/gateway'
import { $activeGatewayProfile, $newChatConnectionId, $newChatProfile, $newChatRoute } from '@/store/profile'
import { $projectScope, ALL_PROJECTS } from '@/store/project-scope'
import * as session from '@/store/session'
import * as states from '@/store/session-states'

import { $workspaceIsPage } from '../routes'

import { openNewSessionTab } from './new-session-tab'

vi.mock('@/store/profile', async original => ({
  ...(await original<Record<string, unknown>>()),
  ensureGatewayAgent: vi.fn(async () => undefined),
  ensureGatewayProfile: vi.fn(async () => undefined)
}))
vi.mock('@/store/gateway', async original => ({
  ...(await original<Record<string, unknown>>()),
  activeGatewayConnectionId: vi.fn(() => 'old-host'),
  requestGatewayForAgent: vi.fn(),
  retainGatewayForAgent: vi.fn(async () => () => undefined)
}))

beforeAll(() => {
  const disposeWorkspace = registry.register({
    area: 'panes',
    data: { placement: 'main', uncloseable: true },
    id: 'workspace',
    render: () => null,
    title: 'Chat'
  })

  tree.watchContributedPanes()
  paneMirror({
    source: states.$sessionTiles,
    key: tile => tile.storedSessionId,
    prefix: 'session-tile',
    dir: () => 'center',
    minWidth: '20rem',
    title: id => id,
    render: () => null,
    close: states.closeSessionTile
  })()

  return disposeWorkspace
})

const OLD = { connectionId: 'old-host', profile: 'old-profile' }

function mountPlus() {
  const ref = <T,>(current: T) => ({ current })

  const updateSessionState = (id: string, updater: (state: ClientSessionState) => ClientSessionState) => {
    const next = updater(states.$sessionStates.get()[id] ?? createClientSessionState())
    states.$sessionStates.set({ ...states.$sessionStates.get(), [id]: next })

    return next
  }

  const { result } = renderHook(() =>
    useSessionActions({
      activeSessionId: 'existing-runtime',
      activeSessionIdRef: ref<string | null>('existing-runtime'),
      busyRef: ref(false),
      creatingSessionRef: ref(false),
      ensureSessionState: () => createClientSessionState(),
      getRouteToken: () => 'route',
      getRoutedStoredSessionId: () => null,
      navigate: vi.fn(),
      requestGateway: vi.fn(async () => ({}) as never),
      resetViewSync: vi.fn(),
      routedSessionId: null,
      runtimeIdByStoredSessionIdRef: ref(new Map()),
      selectedStoredSessionId: null,
      selectedStoredSessionIdRef: ref<string | null>(null),
      sessionStateByRuntimeIdRef: ref(new Map()),
      syncSessionStateToView: vi.fn(),
      updateSessionState
    })
  )

  return () => openNewSessionTab(result.current.openNewSessionTile)
}

const flush = () =>
  act(async () => {
    // Two ticks: the create resolves in a microtask, and the focus request it
    // dispatches is itself deferred a tick (so a click handler can finish).
    await new Promise(resolve => setTimeout(resolve, 0))
    await new Promise(resolve => setTimeout(resolve, 0))
  })

/** Composer focus requests are a window event; collect the ones for tiles. */
function collectComposerFocus(): () => string[] {
  const targets: string[] = []
  const listener = (event: Event) => {
    const detail = (event as CustomEvent<{ target?: string }>).detail
    const target = detail?.target

    if (target) {
      targets.push(target)
    }
  }

  window.addEventListener('hermes:composer-focus', listener)

  return () => {
    window.removeEventListener('hermes:composer-focus', listener)

    return targets
  }
}

function reset() {
  states.$sessionTiles.get().forEach(tile => states.discardSessionTile(tile.storedSessionId))
  states.$sessionStates.set({})
  tree.$layoutTree.set(null)
  tree.$activeTreeGroup.set(null)
  session._resetSessionOwnerHintsForTests()
  session.$selectedStoredSessionId.set(null)
  session.setActiveSessionId(null)
  session.setSessions([])
  session.setConnection(null)
  clearSessionDraft(freshDraftScope())
  $workspaceIsPage.set(false)
  $defaultProfileRoute.set(null)
  $newChatRoute.set(null)
  $newChatProfile.set(null)
  $newChatConnectionId.set(null)
  window.localStorage.clear()
}

beforeEach(async () => {
  reset()
  tree.declareDefaultTree(model.group(['workspace'], { active: 'workspace', id: 'main' }))
  $activeGatewayProfile.set('old-profile')
  $projectScope.set(ALL_PROJECTS)
  window.hermesDesktop = { profile: { setDefault: async (route: DesktopProfileRoute) => route } } as never
  vi.mocked(requestGatewayForAgent).mockReset()
  await setDefaultProfile(OLD)
  session.$selectedStoredSessionId.set('loaded-chat')
  session.setActiveSessionId('existing-runtime')
})

afterEach(() => {
  cleanup()
  reset()
  vi.clearAllMocks()
})

describe('new session tab focus', () => {
  it('fronts the new tab AND puts the caret in it', async () => {
    vi.mocked(requestGatewayForAgent).mockResolvedValue({
      info: {},
      session_id: 'rt-1',
      stored_session_id: 'draft-1'
    })

    const plus = mountPlus()
    const focusTargets = collectComposerFocus()

    plus()
    await flush()

    const stored = states.$sessionTiles.get()[0]?.storedSessionId
    expect(stored).toBeTruthy()

    // The pane is the zone's active tab — the tab the user asked for is the
    // one in front, not just another slot in the strip.
    const tree$ = tree.$layoutTree.get()
    const group = tree$ && model.findGroupOfPane(tree$, `session-tile:${stored}`)
    expect(group?.active).toBe(`session-tile:${stored}`)
    expect(tree.$activeTreeGroup.get()).toBe(group?.id)

    // …and keyboard focus follows it, so the next keystroke lands in the new
    // chat instead of the one that was already open.
    expect(focusTargets()).toContain(`tile:${stored}`)
  })
})
