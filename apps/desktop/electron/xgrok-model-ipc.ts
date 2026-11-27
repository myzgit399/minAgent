// xGrok model catalog + per-model proxy policy.
//
// The Grok Build TUI resolves its model list from `~/.grok/config.toml`
// (`[model.<id>]` sections, including the ones minAgent mirrors from its own
// `providers:` catalogue). This module surfaces that list to the xGrok tab,
// grouped by provider exactly the way minAgent's composer groups its models.
//
// The proxy policy is NOT stored separately here. It is read/written through
// minAgent's own backend `GET/PUT /api/config` — the exact same source the
// Settings → Model → main-model "Proxy URL" field uses — so the two UIs share
// one source of truth (including profile scope). A per-model toggle writes
// `model_proxy.models[<key>]` as a sparse deep-merged PUT, exactly like
// minAgent's model-options menu does.

import { existsSync, readFileSync, writeFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { join } from 'node:path'

import type { IpcMain } from 'electron'
import { parse as parseYaml } from 'yaml'

import { resolveMainHermesHome } from './main-hermes-home'

export interface XGrokCatalogModel {
  id: string
  label: string
  group: string
  groupLabel: string
  mappedTo?: string
  baseUrl?: string
  ready?: boolean
  blockedBy?: string
  proxyEnabled: boolean
  /** Credit multiplier badge (倍率), e.g. "0.6X" — same source as minAgent. */
  multiplier?: string
}

export interface XGrokCatalogGroup {
  id: string
  label: string
  models: XGrokCatalogModel[]
}

export interface XGrokCatalogPayload {
  available: boolean
  groups: XGrokCatalogGroup[]
  models: XGrokCatalogModel[]
  defaultModel: string
  proxyUrl: string
  source: string
  error?: string
}

export interface XGrokModelDeps {
  rememberLog: (line: string) => void
  /** minAgent backend request (same transport as window.hermesDesktop.api). */
  api: (request: { method: string; path: string; body?: unknown }) => Promise<unknown>
}

interface HermesCatalogSpec {
  id: string
  provider: string
  baseUrl: string
  apiKey: string
}

/** Read the authoritative static model catalog from minAgent's config.yaml.
 *
 * Both pickers must show exactly the models minAgent offers. A provider's
 * `models` may be a list or a mapping of per-model overrides (keys are ids);
 * when neither exists we fall back to `default_model`. This is the same rule
 * `readHermesModelSpecs()` uses, plus the mapping case that bridge misses.
 */
function readHermesCatalogSpecs(): HermesCatalogSpec[] {
  try {
    const configPath = hermesConfigPath()
    if (!existsSync(configPath)) {
      return []
    }

    const doc = parseYaml(readFileSync(configPath, 'utf8')) as unknown
    const providers = (doc as { providers?: Record<string, unknown> } | null)?.providers
    if (!providers || typeof providers !== 'object') {
      return []
    }

    const specs: HermesCatalogSpec[] = []
    for (const [provider, raw] of Object.entries(providers)) {
      if (!raw || typeof raw !== 'object') {
        continue
      }

      const cfg = raw as Record<string, unknown>
      const baseUrl = String(cfg.api ?? '').trim()
      const keyEnv = String(cfg.key_env ?? '').trim()
      const apiKey = String(cfg.api_key ?? '').trim() || (keyEnv ? String(process.env[keyEnv] ?? '').trim() : '')
      const listed = cfg.models

      let ids: string[] = []
      if (Array.isArray(listed)) {
        ids = listed.filter((m): m is string => typeof m === 'string' && Boolean(m.trim()))
      } else if (listed && typeof listed === 'object') {
        ids = Object.keys(listed as object).filter(m => m.trim())
      }

      if (!ids.length && cfg.default_model) {
        ids = [String(cfg.default_model).trim()]
      }

      for (const id of ids) {
        specs.push({ id, provider, baseUrl, apiKey })
      }
    }

    return specs
  } catch {
    return []
  }
}

/** Mirror minAgent's full catalog into `~/.grok/config.toml`.
 *
 * The native Grok TUI resolves `base_url` per `[model.<id>]` section, so every
 * model minAgent can run must exist there or the turn 404s. Unlike the older
 * add-only bridge this is a real sync: it also fills missing fields on sections
 * that already exist. Idempotent and fail-soft (a read-only home is tolerated).
 */
const MIRROR_BEGIN = '# >>> minAgent static catalog mirror (Refresh-LLMs)'
const MIRROR_END = '# <<< minAgent static catalog mirror'

function mirrorCatalogToGrok(specs: HermesCatalogSpec[]): void {
  if (!specs.length) {
    return
  }
  const path = join(grokHome(), 'config.toml')
  let text = ''

  try {
    text = existsSync(path) ? readFileSync(path, 'utf8') : ''
  } catch {
    return
  }

  // TOML bare keys may not contain dots: `[model.glm-5.4]` parses as the
  // nested table model.glm.5.4, not the literal id "glm-5.4". Quote any id that
  // is not a plain [A-Za-z0-9_-] token.
  const mkKey = (id: string) => (/^[A-Za-z0-9_-]+$/.test(id) ? id : `"${id.replace(/"/g, '\\"')}"`)
  const q = (value: string) => `"${value.replace(/"/g, '\\"')}"`

  // Id of a section from its header line (both plain and quoted forms).
  const headerId = (line: string): string | null => {
    const h = /^\[model\.(?:"([^"]+)"|([^\]]+))\]$/.exec(line.trim())

    return h ? (h[1] || h[2] || '').trim() : null
  }

  // Self-heal: drop any previous mirror block we wrote, including the older
  // unmarked variant whose header said "Mirrored from minAgent config.yaml".
  let base = text
  const begin = base.indexOf(MIRROR_BEGIN)

  if (begin >= 0) {
    const end = base.indexOf(MIRROR_END, begin)
    base = end >= 0 ? base.slice(0, begin) + base.slice(end + MIRROR_END.length) : base.slice(0, begin)
  }

  base = base.replace(/\n?# Mirrored from minAgent config\.yaml \(Refresh-LLMs\)[^\n]*\n?/g, '\n')

  // Drop malformed model stubs written by the old buggy mirror: an UNQUOTED
  // dotted header like `[model.glm-5.4]` is parsed as nested tables by TOML,
  // not the literal id. Remove the header and its body up to the next section.
  const cleanedLines: string[] = []
  const rawLines = base.split(/\r?\n/)

  for (let i = 0; i < rawLines.length; i++) {
    const line = rawLines[i]
    const h = /^\[model\.([^\]"]+)\]$/.exec(line.trim())

    if (h && h[1].includes('.')) {
      // skip this header and its body (until the next [section] or mirror end)
      i++

      while (i < rawLines.length && !rawLines[i].trim().startsWith('[') && !rawLines[i].includes(MIRROR_END)) {
        i++
      }
      i--

      continue
    }

    cleanedLines.push(line)
  }

  base = cleanedLines.join('\n')

  // Which ids already have a real section outside the mirror block?
  const present = new Set<string>()

  for (const line of base.split(/\r?\n/)) {
    const id = headerId(line)

    if (id) {
      present.add(id)
    }
  }

  const blocks: string[] = []

  for (const spec of specs) {
    if (!spec.id || present.has(spec.id)) {
      continue
    }
    present.add(spec.id)
    blocks.push(
      [
        `[model.${mkKey(spec.id)}]`,
        `model = ${q(spec.id)}`,
        spec.baseUrl ? `base_url = ${q(spec.baseUrl)}` : '',
        'api_backend = "chat_completions"',
        `provider_name = ${q(spec.provider)}`,
        `name = ${q(spec.id)}`,
        spec.apiKey ? `api_key = ${q(spec.apiKey)}` : ''
      ]
        .filter(Boolean)
        .join('\n')
    )
  }

  try {
    // Always (re)write the block, even when empty, so a stale mirror from an
    // older config is removed. This makes the sync self-healing & idempotent.
    const trimmed = base.replace(/\s+$/, '')

    const addition = blocks.length
      ? `${trimmed ? '\n\n' : ''}${MIRROR_BEGIN}\n${blocks.join('\n\n')}\n${MIRROR_END}\n`
      : `${trimmed ? '\n' : ''}`

    writeFileSync(path, `${trimmed}${addition}`, 'utf8')
  } catch {
    /* read-only home: the picker still lists them from config.yaml */
  }
}

function grokHome(): string {
  const fromEnv = process.env.GROK_HOME

  return fromEnv && fromEnv.trim() ? fromEnv : join(homedir(), '.grok')
}

function hermesConfigPath(): string {
  return join(resolveMainHermesHome(homedir()), 'config.yaml')
}

function stripQuotes(value: string): string {
  return value.replace(/^["']|["']$/g, '').trim()
}

interface ModelProxyState {
  url: string
  models: Record<string, boolean>
}

/** Extract model_proxy from a backend /api/config payload. */
function extractModelProxy(config: unknown): ModelProxyState {
  const state: ModelProxyState = { url: '', models: {} }
  const section = (config as { model_proxy?: Record<string, unknown> } | null)?.model_proxy

  if (!section || typeof section !== 'object') {
    return state
  }

  if (typeof section.url === 'string') {
    state.url = section.url.trim()
  }

  if (section.models && typeof section.models === 'object') {
    for (const [key, value] of Object.entries(section.models as Record<string, unknown>)) {
      state.models[key] =
        value === true || (typeof value === 'string' && ['1', 'true', 'yes', 'on'].includes(value.trim().toLowerCase()))
    }
  }

  return state
}

/** Fallback: read model_proxy from the on-disk config.yaml when the API is unavailable. */
function readModelProxyStateFile(): ModelProxyState {
  const path = hermesConfigPath()

  if (!existsSync(path)) {
    return { url: '', models: {} }
  }

  try {
    return extractModelProxy(parseYaml(readFileSync(path, 'utf8')) as unknown)
  } catch {
    return { url: '', models: {} }
  }
}

/** Read minAgent's per-model proxy policy from the SAME source as its UI. */
export async function readModelProxyState(deps: XGrokModelDeps): Promise<ModelProxyState> {
  try {
    const config = await deps.api({ method: 'GET', path: '/api/config' })
    const state = extractModelProxy(config)

    // The backend /api/config merges DEFAULT_CONFIG; if it lacks model_proxy
    // entirely, fall back to disk (covers a just-saved file before backend sync).
    if (!state.url && Object.keys(state.models).length === 0) {
      const disk = readModelProxyStateFile()

      return disk.url || Object.keys(disk.models).length ? disk : state
    }

    return state
  } catch {
    return readModelProxyStateFile()
  }
}

/** Stable key matching agent/model_proxy.py::model_proxy_key. */
export function modelProxyKey(provider: string, id: string): string {
  const slug = (provider || '').trim()
  const name = (id || '').trim()

  return slug && name ? `${slug}::${name}` : name || slug
}

/** Is this model toggled on for the proxy (via any accepted key)? */
export function isModelProxyEnabled(state: ModelProxyState, provider: string, id: string): boolean {
  const slug = (provider || '').trim()
  const name = (id || '').trim()
  const candidates = [modelProxyKey(slug, name), name, slug].filter(Boolean)

  for (const key of Object.keys(state.models)) {
    const [prefix, model] = key.split('::')

    if (model === name && prefix?.split(':').some(part => part === slug)) {
      candidates.push(key)
    }
  }

  return candidates.some(key => state.models[key] === true)
}

export function proxyUrlForModel(state: ModelProxyState, provider: string, id: string): string {
  return isModelProxyEnabled(state, provider, id) ? state.url.trim() : ''
}

/** Credit multiplier labels (倍率) from minAgent's shared config.yaml.
 *
 * Both surfaces — the minAgent composer and the Grok Build picker — read the
 * SAME ``model_multipliers`` section, written by the Refresh-LLMs skill. Keys
 * may be bare ids or ``provider::model``; both collapse to the bare id here so
 * a `[model.<id>]` section matches. Never throws.
 */
function readMultiplierLabels(): Map<string, string> {
  const out = new Map<string, string>()

  try {
    const path = hermesConfigPath()

    if (!existsSync(path)) {
      return out
    }
    const doc = parseYaml(readFileSync(path, 'utf8')) as unknown
    const section = (doc as { model_multipliers?: Record<string, unknown> } | null)?.model_multipliers

    if (!section || typeof section !== 'object') {
      return out
    }

    const set = (key: string, raw: unknown) => {
      const n = Number(raw)

      if (!Number.isFinite(n) || n <= 0) {
        return
      }
      const text = n.toFixed(2).replace(/0+$/, '').replace(/\.$/, '')
      // `custom:codebuddy::glm-5.4` must collapse to `glm-5.4`, not to its
      // provider half — hence lastIndexOf, not split.
      const bare = key.includes('::')
        ? key.slice(key.lastIndexOf('::') + 2)
        : key.includes(':')
          ? key.slice(key.lastIndexOf(':') + 1)
          : key

      if (bare) {
        out.set(bare, `${text}X`)
      }
    }

    // Unqualified keys first, qualified keys win.
    for (const [key, value] of Object.entries(section)) {
      if (!key.includes(':')) {
        set(key, value)
      }
    }

    for (const [key, value] of Object.entries(section)) {
      if (key.includes(':')) {
        set(key, value)
      }
    }
  } catch {
    /* a broken config never breaks the picker */
  }

  return out
}

/** Read the grok model catalogue, applying minAgent's proxy policy. */
export async function readCatalog(deps: XGrokModelDeps): Promise<XGrokCatalogPayload> {
  const proxy = await readModelProxyState(deps)
  const multipliers = readMultiplierLabels()
  const specs = readHermesCatalogSpecs()
  // Keep the native Grok TUI's model list in lockstep with minAgent's, then
  // read the (now mirrored) config.toml below. This is the bridge the picker
  // was missing — previously only the unrelated `xgrok:models` API mirrored.
  mirrorCatalogToGrok(specs)
  const path = join(grokHome(), 'config.toml')
  const models: XGrokCatalogModel[] = []
  let defaultModel = ''
  const mappings = new Map<string, string>()

  try {
    if (!existsSync(path)) {
      throw new Error(`未找到 ${path}`)
    }
    const text = readFileSync(path, 'utf8')
    let section = ''

    for (const rawLine of text.split(/\r?\n/)) {
      const line = rawLine.trim()

      if (!line || line.startsWith('#')) {
        continue
      }
      const header = /^\[([^\]]+)\]$/.exec(line)

      if (header) {
        section = header[1].trim()

        continue
      }

      const kv = /^([A-Za-z0-9_.\-"']+)\s*=\s*(.+)$/.exec(line)

      if (!kv) {
        continue
      }
      const key = stripQuotes(kv[1])
      const value = stripQuotes(kv[2])

      if (section === 'models' && key === 'default') {
        defaultModel = value

        continue
      }

      if (section === 'model-mappings') {
        mappings.set(key, value)

        continue
      }

      const modelSection = /^model\.(.+)$/.exec(section)

      if (!modelSection) {
        continue
      }
      const id = stripQuotes(modelSection[1])
      let model = models.find(m => m.id === id)

      if (!model) {
        model = { id, label: id, group: 'grok', groupLabel: 'Grok', proxyEnabled: false }
        models.push(model)
      }

      if (key === 'name' && value) {
        model.label = value
      } else if (key === 'provider_name' && value) {
        model.group = value
        model.groupLabel = value
      } else if (key === 'model' && value && value !== id) {
        model.mappedTo = value
      } else if (key === 'base_url' && value) {
        model.baseUrl = value
      }
    }
  } catch (err) {
    return {
      available: true,
      groups: [],
      models: [],
      defaultModel: 'deepseek-flash',
      proxyUrl: proxy.url,
      source: path,
      error: err instanceof Error ? err.message : String(err)
    }
  }

  // The picker shows EXACTLY minAgent's static catalog: every spec in
  // config.yaml is present, and stale grok-only sections are omitted. Details
  // (name/base_url/provider) come from the mirrored grok section when present,
  // else from the spec itself — so the list can never drift from minAgent.
  if (specs.length) {
    const byId = new Map(models.map(m => [m.id, m]))
    const authoritative: XGrokCatalogModel[] = []

    for (const spec of specs) {
      const existing = byId.get(spec.id)

      if (existing) {
        if (!existing.group || existing.group === 'grok') {
          existing.group = spec.provider
          existing.groupLabel = spec.provider
        }

        if (!existing.baseUrl) {
          existing.baseUrl = spec.baseUrl
        }
        authoritative.push(existing)
      } else {
        authoritative.push({
          id: spec.id,
          label: spec.id,
          group: spec.provider,
          groupLabel: spec.provider,
          baseUrl: spec.baseUrl,
          proxyEnabled: false
        })
      }
    }

    models.length = 0
    models.push(...authoritative)
  }

  for (const model of models) {
    const mapped = mappings.get(model.id)

    if (mapped && !model.mappedTo) {
      model.mappedTo = mapped
    }
    model.ready = Boolean(model.baseUrl || model.mappedTo || /^grok\b/i.test(model.id))
    model.proxyEnabled = isModelProxyEnabled(proxy, model.group, model.id)
    // Same multiplier source/display as the minAgent composer.
    model.multiplier = multipliers.get(model.id) ?? (model.mappedTo ? multipliers.get(model.mappedTo) : undefined)
  }

  const groupMap = new Map<string, XGrokCatalogGroup>()

  for (const model of models) {
    let group = groupMap.get(model.group)

    if (!group) {
      group = { id: model.group, label: model.groupLabel, models: [] }
      groupMap.set(model.group, group)
    }
    group.models.push(model)
  }

  return {
    available: true,
    groups: [...groupMap.values()],
    models,
    defaultModel: defaultModel || models[0]?.id || 'deepseek-flash',
    proxyUrl: proxy.url,
    source: path
  }
}

/** Persist a per-model proxy toggle via minAgent's backend (sparse deep-merge PUT). */
export async function setModelProxy(
  deps: XGrokModelDeps,
  provider: string,
  id: string,
  enabled: boolean
): Promise<{ ok: boolean; error?: string }> {
  try {
    // Sparse write: only the toggled model key, deep-merged server-side.
    // minAgent models proxy state as bool — true = proxy, false = force-direct.
    await deps.api({
      method: 'PUT',
      path: '/api/config',
      body: { config: { model_proxy: { models: { [id]: enabled } } } }
    })

    return { ok: true }
  } catch (err) {
    return { ok: false, error: `写入代理配置失败: ${err instanceof Error ? err.message : String(err)}` }
  }
}

export function registerXGrokModelIpc(ipcMain: Pick<IpcMain, 'handle'>, deps: XGrokModelDeps) {
  ipcMain.handle('xgrok:model:catalog', () => readCatalog(deps))
  ipcMain.handle('xgrok:model:proxy', async (_event, payload: { provider: string; id: string; enabled: boolean }) => {
    const result = await setModelProxy(
      deps,
      String(payload?.provider || ''),
      String(payload?.id || ''),
      Boolean(payload?.enabled)
    )

    if (result.ok) {
      deps.rememberLog(`[xgrok:model] proxy ${payload?.enabled ? 'on' : 'off'} ${payload?.provider}::${payload?.id}`)
    }

    return result
  })
  ipcMain.handle('xgrok:model:proxyState', () => readModelProxyState(deps))
}
