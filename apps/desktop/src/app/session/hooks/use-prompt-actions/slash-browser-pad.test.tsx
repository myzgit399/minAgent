import { cleanup } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { hermesConfigKey } from '@/app/hooks/use-config-record'
import { queryClient } from '@/lib/query-client'
import { $activeChatKey, $browserPads } from '@/store/browser-pads'
import { $previewTabs } from '@/store/preview'
import { $connection } from '@/store/session'
import { dropSessionState } from '@/store/session-states'

import { actRender, Harness, type HarnessHandle, RUNTIME_SESSION_ID } from './index-test-utils'
import { clearSingleFlightSessionResumeState } from './single-flight-resume'

// `/192.168.0.102:2888 [-p] [-n]` is a browser-pad invocation: it opens the
// address as a live guest page (JS, forms, cookies, history) and never reaches
// the gateway as a command or a prompt. DEFAULT is a pad inside the
// conversation; `-n` asks for a Browser tab instead.

vi.mock('@/hermes', () => ({
  getLatestSessionMessages: vi.fn(async () => ({ messages: [], session_id: 'session' })),
  getProfiles: vi.fn(async () => ({ profiles: [] })),
  getHermesConfig: vi.fn(async () => ({ display: { timestamps: false } })),
  getHermesConfigDefaults: vi.fn(async () => ({})),
  getSession: vi.fn(),
  PROMPT_SUBMIT_REQUEST_TIMEOUT_MS: 1_800_000,
  setApiRequestProfile: vi.fn(),
  transcribeAudio: vi.fn()
}))

vi.mock('@/store/gateway', async importOriginal => ({
  ...(await importOriginal<Record<string, unknown>>()),
  requestGatewayForAgent: vi.fn()
}))

type Responder = (method: string, params?: Record<string, unknown>) => unknown

function gateway(respond: Responder) {
  return vi.fn(async (method: string, params?: Record<string, unknown>) => (respond(method, params) ?? {}) as never)
}

async function mount(requestGateway: ReturnType<typeof gateway>) {
  let handle: HarnessHandle | null = null

  await actRender(
    <Harness onReady={h => (handle = h)} refreshSessions={async () => undefined} requestGateway={requestGateway} />
  )

  return handle!
}

const browserTabs = () => $previewTabs.get().filter(tab => tab.target.kind === 'url')
const pads = () => $browserPads.get()

beforeEach(() => {
  clearSingleFlightSessionResumeState()
  $connection.set({ mode: 'local', wsUrl: 'ws://localhost/api/ws?native_dial=unminted' } as never)
  $previewTabs.set([])
  $browserPads.set([])
  $activeChatKey.set('chat-under-test')
})

afterEach(() => {
  cleanup()
  $connection.set(null)
  $previewTabs.set([])
  $browserPads.set([])
  queryClient.removeQueries({ queryKey: hermesConfigKey() })
  dropSessionState(RUNTIME_SESSION_ID)
  vi.restoreAllMocks()
})

describe('browser-pad slash', () => {
  it('opens the address in the conversation by default, never as a command', async () => {
    const requestGateway = gateway(() => ({}))
    const handle = await mount(requestGateway)

    await handle.submitText('/192.168.0.102:2888')

    expect(pads()).toHaveLength(1)
    expect(pads()[0]).toMatchObject({ chatKey: 'chat-under-test', proxy: false, url: 'http://192.168.0.102:2888' })
    // Default is in-conversation: no Browser tab.
    expect(browserTabs()).toHaveLength(0)
    // No slash.exec, no prompt.submit: the pad is entirely client-side.
    expect(requestGateway.mock.calls.filter(([method]) => method === 'slash.exec')).toHaveLength(0)
    expect(requestGateway.mock.calls.filter(([method]) => method === 'prompt.submit')).toHaveLength(0)
  })

  it('opens in a Browser tab when -n is given', async () => {
    const handle = await mount(gateway(() => ({})))

    await handle.submitText('/example.com:8080 -n')

    expect(pads()).toHaveLength(0)
    expect(browserTabs()).toHaveLength(1)
    expect(browserTabs()[0]?.target).toMatchObject({ kind: 'url', url: 'http://example.com:8080' })
  })

  it('routes the pad through the configured proxy when -p is given', async () => {
    queryClient.setQueryData(hermesConfigKey(), { model_proxy: { url: 'http://192.168.0.102:2888' } })
    const handle = await mount(gateway(() => ({})))

    await handle.submitText('/example.com:8080 -p')

    expect(pads()[0]?.url).toBe('http://example.com:8080')
    expect(pads()[0]?.proxy).toBe(true)
  })

  it('refuses -p when no proxy is configured rather than going direct', async () => {
    const handle = await mount(gateway(() => ({})))

    await handle.submitText('/example.com -p')

    expect(pads()).toHaveLength(0)
    expect(browserTabs()).toHaveLength(0)
  })

  it('leaves ordinary slash commands on the command path', async () => {
    const requestGateway = gateway(() => ({ output: 'ok' }))
    const handle = await mount(requestGateway)

    await handle.submitText('/help')

    expect(pads()).toHaveLength(0)
    expect(browserTabs()).toHaveLength(0)
  })
})
