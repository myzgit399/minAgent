// Static model catalog contract: minAgent (config.yaml) and the embedded
// Grok Build picker must show the SAME model list with the SAME multiplier
// badges. This suite pins that: the picker derives its list from
// `providers.*.models` in config.yaml, mirrors it into ~/.grok/config.toml so
// the native TUI can resolve `base_url` per model, and never probes a supplier.

import { mkdtempSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { readCatalog } from './xgrok-model-ipc'

const CONFIG_YAML = `model_catalog:
  static_only: true
providers:
  deepseek:
    api: https://api.deepseek.com/v1
    key_env: DEEPSEEK_API_KEY
    default_model: deepseek-flash
    models:
      - deepseek-flash
      - deepseek-chat
  codebuddy:
    api: https://copilot.tencent.com/v2
    default_model: auto
    models:
      auto: {}
      glm-5.4: {}
model_multipliers:
  deepseek-chat: 0.6
  "custom:codebuddy::glm-5.4": 0.69
`

const GROK_TOML = `[features]
inline_turn_status = true
remote_fetch = false

# Stale section from an older sync: model, but no base_url.
[model.removed-model]
model = "removed-model"
name = "removed-model"
`

let home: string
let grokHome: string
const saved = { HERMES_HOME: process.env.HERMES_HOME, GROK_HOME: process.env.GROK_HOME }

beforeEach(() => {
  home = mkdtempSync(join(tmpdir(), 'xgrok-catalog-hermes-'))
  grokHome = mkdtempSync(join(tmpdir(), 'xgrok-catalog-grok-'))
  writeFileSync(join(home, 'config.yaml'), CONFIG_YAML, 'utf8')
  writeFileSync(join(grokHome, 'config.toml'), GROK_TOML, 'utf8')
  process.env.HERMES_HOME = home
  process.env.GROK_HOME = grokHome
  mkdirSync(home, { recursive: true })
})

afterEach(() => {
  process.env.HERMES_HOME = saved.HERMES_HOME ?? ''
  process.env.GROK_HOME = saved.GROK_HOME ?? ''
  if (!saved.HERMES_HOME) {
    delete process.env.HERMES_HOME
  }
  if (!saved.GROK_HOME) {
    delete process.env.GROK_HOME
  }
})

const deps = { api: async () => ({}) }

describe('readCatalog static model catalog', () => {
  it('lists exactly the models declared in config.yaml, grouped by provider', async () => {
    const payload = await readCatalog(deps)
    expect(payload.models.map(m => m.id).sort()).toEqual(
      ['auto', 'deepseek-chat', 'deepseek-flash', 'glm-5.4'].sort()
    )
    // The stale grok-only section is dropped: the picker never offers a model
    // minAgent cannot run.
    expect(payload.models.some(m => m.id === 'removed-model')).toBe(false)

    const groups = Object.fromEntries(payload.models.map(m => [m.id, m.group]))
    expect(groups['deepseek-flash']).toBe('deepseek')
    expect(groups['glm-5.4']).toBe('codebuddy')
  })

  it('carries base_url so the native TUI can resolve every model', async () => {
    const payload = await readCatalog(deps)
    const byId = new Map(payload.models.map(m => [m.id, m]))
    expect(byId.get('deepseek-chat')?.baseUrl).toBe('https://api.deepseek.com/v1')
    expect(byId.get('glm-5.4')?.baseUrl).toBe('https://copilot.tencent.com/v2')
  })

  it('shows the same multiplier badges as the minAgent composer', async () => {
    const payload = await readCatalog(deps)
    const byId = new Map(payload.models.map(m => [m.id, m]))
    expect(byId.get('deepseek-chat')?.multiplier).toBe('0.6X')
    // Qualified key collapses to the bare model id.
    expect(byId.get('glm-5.4')?.multiplier).toBe('0.69X')
    expect(byId.get('deepseek-flash')?.multiplier).toBeUndefined()
  })

  it('mirrors the catalog into grok config.toml idempotently', async () => {
    await readCatalog(deps)
    const first = readFileSync(join(grokHome, 'config.toml'), 'utf8')
    expect(first).toContain('# >>> minAgent static catalog mirror')
    expect(first).toContain('base_url = "https://api.deepseek.com/v1"')
    // Dotted ids must be quoted, or TOML parses them as nested tables.
    expect(first).toContain('[model."glm-5.4"]')

    await readCatalog(deps)
    expect(readFileSync(join(grokHome, 'config.toml'), 'utf8')).toBe(first)
  })
})
