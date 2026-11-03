// @vitest-environment happy-dom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createApp, nextTick, reactive, type App } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { i18n, setLocale } from '../../i18n'
import { ApiError } from '../../api/http'
import * as api from '../../api/beatPrompt'
import * as provider from '../../api/openrouter'
import type { BeatDocumentSummary, BeatKitInfo, BeatPromptJob, OpenRouterCatalog, OpenRouterQuote } from '../../api/generated'
import { beatDocument, beatKit } from './beatTestFixtures'
import BeatPromptPanel from './BeatPromptPanel.vue'

vi.mock('../../api/beatPrompt', () => ({ quoteBeatPrompt: vi.fn(), submitBeatPrompt: vi.fn(), listBeatPromptJobs: vi.fn(), publishBeatPrompt: vi.fn() }))
vi.mock('../../api/openrouter', () => ({ getProviderStatus: vi.fn(), getProviderCatalog: vi.fn(), refreshProviderCatalog: vi.fn() }))
let app: App | undefined
const catalog: OpenRouterCatalog = { models: [{ id: 'openai/gpt-4.1-mini', name: 'GPT-4.1 Mini', kind: 'beat_plan', fingerprint: 'a'.repeat(64), prices: [] }], fingerprint: 'b'.repeat(64), fetched_at: '2026-11-03', expires_at: 9999999999 }
const quote: OpenRouterQuote = { id: 'c'.repeat(32), kind: 'beat_plan', model_id: 'openai/gpt-4.1-mini', model_fingerprint: 'a'.repeat(64), request_fingerprint: 'd'.repeat(64), estimated_usd: .006, expires_at: 9999999999, transfers: ['prompt'] }
function job(status: BeatPromptJob['status'] = 'ready'): BeatPromptJob { return { id: 'e'.repeat(32), status, created_at: '2026-11-03', updated_at: '2026-11-03T12:00:00Z', request: { prompt: 'Warm jazz', title: 'Idea', kit_id: 'test-kit', kit_manifest_sha256: beatKit().sha256, seed: 4471 }, receipt_id: 'f'.repeat(32), summary: 'Swung drums and bass', document: status === 'ready' ? beatDocument() : null, created_documents: [] } }
const saved: BeatDocumentSummary[] = [{ id: '7'.repeat(32), revision: 0, title: 'Planned beat', bpm: 120, updated_at: '2026-11-03T12:00:00Z' }]
async function settle() { for (let i = 0; i < 16; i++) await nextTick() }
async function mount(listeners: { kits?: BeatKitInfo[]; onCreated?: (items: BeatDocumentSummary[]) => void; onRender?: (items: BeatDocumentSummary[]) => void; onOpen?: (id: string) => void } = {}) {
  const node = document.body.appendChild(document.createElement('div'))
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: { render: () => null } }, { path: '/settings', component: { render: () => null } }] })
  await router.push('/')
  app = createApp(BeatPromptPanel, { kits: [beatKit()], ...listeners }).use(i18n).use(router); app.mount(node); await settle(); return node
}
function button(node: HTMLElement, text: string) { const el = [...node.querySelectorAll('button')].find(item => item.textContent?.trim() === text); if (!el) throw new Error(`Missing ${text}`); return el }
async function fill(node: HTMLElement, name: string, value: string) { const el = node.querySelector(`[name="${name}"]`); if (!(el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement)) throw new Error(`Missing ${name}`); el.value = value; el.dispatchEvent(new Event('input', { bubbles: true })); await settle() }
async function approve(node: HTMLElement) { const el = node.querySelector<HTMLInputElement>('input[type=checkbox]'); if (!el) throw new Error('Missing approval'); el.checked = true; el.dispatchEvent(new Event('change', { bubbles: true })); await settle() }
async function review(node: HTMLElement) { await fill(node, 'beat-prompt', 'Warm jazz'); button(node, 'Review estimate (free)').click(); await settle() }
beforeEach(() => {
  vi.resetAllMocks(); vi.useFakeTimers(); vi.setSystemTime(new Date('2026-11-03T12:00:00Z')); setLocale('en')
  vi.mocked(provider.getProviderStatus).mockResolvedValue({ enabled: true, credential_configured: true })
  vi.mocked(provider.getProviderCatalog).mockResolvedValue(catalog); vi.mocked(provider.refreshProviderCatalog).mockResolvedValue(catalog)
  vi.mocked(api.listBeatPromptJobs).mockResolvedValue({ jobs: [] }); vi.mocked(api.quoteBeatPrompt).mockResolvedValue(quote)
  vi.mocked(api.submitBeatPrompt).mockResolvedValue(job('queued')); vi.mocked(api.publishBeatPrompt).mockResolvedValue({ documents: saved })
})
afterEach(() => { app?.unmount(); app = undefined; document.body.replaceChildren(); vi.clearAllTimers(); vi.useRealTimers() })

it('loads history and cached models without paid calls or automatic model refresh', async () => {
  const node = await mount()
  expect(node.textContent).toContain('Describe your beat')
  expect(api.listBeatPromptJobs).toHaveBeenCalledOnce(); expect(api.quoteBeatPrompt).not.toHaveBeenCalled(); expect(api.submitBeatPrompt).not.toHaveBeenCalled(); expect(provider.refreshProviderCatalog).not.toHaveBeenCalled()
})
it('requires a quote and charge plus transfer approval, and drops approval on request edits', async () => {
  const node = await mount(); await review(node)
  expect(api.quoteBeatPrompt).toHaveBeenCalledWith(expect.objectContaining({ prompt: 'Warm jazz', kit_id: 'test-kit', kit_manifest_sha256: beatKit().sha256 }), expect.any(AbortSignal))
  expect(node.textContent).toContain('$0.006000'); expect(node.textContent).toContain('kit metadata')
  expect(button(node, 'Plan beat').disabled).toBe(true); await approve(node); expect(button(node, 'Plan beat').disabled).toBe(false)
  await fill(node, 'beat-prompt-title', 'Changed title')
  expect(button(node, 'Plan beat').disabled).toBe(true); expect(node.querySelector('input[type=checkbox]')).toBeNull()
  expect(api.submitBeatPrompt).not.toHaveBeenCalled()
})
it('expires quotes and invalidates approval when the catalog is refreshed', async () => {
  vi.mocked(api.quoteBeatPrompt).mockResolvedValue({ ...quote, expires_at: Date.now() / 1000 + 2 })
  const node = await mount(); await review(node); await approve(node)
  await vi.advanceTimersByTimeAsync(3000); await settle()
  expect(button(node, 'Plan beat').disabled).toBe(true)
  await review(node); await approve(node); button(node, 'Refresh models (free)').click(); await settle()
  expect(node.querySelector('input[type=checkbox]')).toBeNull(); expect(api.submitBeatPrompt).not.toHaveBeenCalled()
})
it('consumes approval and blocks another paid plan after an ambiguous submission until history refresh succeeds', async () => {
  vi.mocked(api.submitBeatPrompt).mockRejectedValue(new TypeError('private network error'))
  const node = await mount(); await review(node); await approve(node); button(node, 'Plan beat').click(); await settle()
  expect(api.submitBeatPrompt).toHaveBeenCalledOnce(); expect(node.textContent).toContain('Refresh plan history before another paid request')
  expect(node.textContent).not.toContain('private network error'); expect(button(node, 'Review estimate (free)').disabled).toBe(true)
  vi.mocked(api.listBeatPromptJobs).mockRejectedValueOnce(new Error('offline'))
  button(node, 'Refresh plan history').click(); await settle(); expect(button(node, 'Review estimate (free)').disabled).toBe(true)
  button(node, 'Refresh plan history').click(); await settle(); expect(button(node, 'Review estimate (free)').disabled).toBe(false)
  expect(api.submitBeatPrompt).toHaveBeenCalledOnce()
})
it('recovers pending plans and stops polling after teardown', async () => {
  vi.mocked(api.listBeatPromptJobs).mockResolvedValue({ jobs: [job('planning')] })
  const node = await mount(); expect(node.textContent).toContain('Planning')
  await vi.advanceTimersByTimeAsync(2500); await settle(); expect(api.listBeatPromptJobs).toHaveBeenCalledTimes(2)
  app?.unmount(); app = undefined; await vi.advanceTimersByTimeAsync(10000)
  expect(api.listBeatPromptJobs).toHaveBeenCalledTimes(2); expect(api.submitBeatPrompt).not.toHaveBeenCalled()
})
it('does not restart polling when an awaited load resolves after teardown', async () => {
  let finish: ((value: { jobs: BeatPromptJob[] }) => void) | undefined
  vi.mocked(api.listBeatPromptJobs).mockImplementation(() => new Promise(resolve => { finish = resolve }))
  await mount(); app?.unmount(); app = undefined; finish?.({ jobs: [job('queued')] }); await settle(); await vi.advanceTimersByTimeAsync(10000)
  expect(api.listBeatPromptJobs).toHaveBeenCalledOnce()
})
it('reviews actual notes, publishes locally, and emits only persisted IDs for render and editing', async () => {
  vi.mocked(api.listBeatPromptJobs).mockResolvedValue({ jobs: [job()] })
  const onCreated = vi.fn(), onRender = vi.fn(), onOpen = vi.fn(), node = await mount({ onCreated, onRender, onOpen })
  expect(node.textContent).toContain('Swung drums and bass'); expect(node.textContent).toContain('120 BPM'); expect(node.textContent).toContain('Drum 1')
  expect(onCreated).not.toHaveBeenCalled()
  await fill(node, 'beat-prompt-count', '1'); button(node, 'Save planned variations (local)').click(); await settle()
  expect(api.publishBeatPrompt).toHaveBeenCalledWith(job().id, { count: 1 }, expect.any(AbortSignal)); expect(onCreated).toHaveBeenCalledWith(saved)
  button(node, 'Render these beats').click(); button(node, 'Edit first beat').click(); await settle()
  expect(onRender).toHaveBeenCalledWith(saved); expect(onOpen).toHaveBeenCalledWith(saved[0]?.id); expect(api.submitBeatPrompt).not.toHaveBeenCalled()
})
it('recovers an ambiguous local publication from history without repeating it', async () => {
  vi.mocked(api.listBeatPromptJobs).mockResolvedValue({ jobs: [job()] }); vi.mocked(api.publishBeatPrompt).mockRejectedValue(new TypeError('offline'))
  const onCreated = vi.fn(), node = await mount({ onCreated })
  button(node, 'Save planned variations (local)').click(); await settle()
  expect(node.textContent).toContain('may already be saved'); expect(button(node, 'Save planned variations (local)').disabled).toBe(true)
  vi.mocked(api.listBeatPromptJobs).mockResolvedValue({ jobs: [{ ...job(), created_documents: saved }] })
  button(node, 'Refresh plan history').click(); await settle()
  expect(onCreated).toHaveBeenCalledWith(saved); expect(api.publishBeatPrompt).toHaveBeenCalledOnce()
})
it('offers OpenRouter settings when credentials are missing and preserves saved history', async () => {
  vi.mocked(provider.getProviderStatus).mockResolvedValue({ enabled: true, credential_configured: false }); vi.mocked(api.listBeatPromptJobs).mockResolvedValue({ jobs: [job('failed')] })
  const node = await mount()
  expect(node.querySelector('a[href="/settings#providers"]')).toBeTruthy(); expect(node.textContent).toContain('may still charge'); expect(button(node, 'Plan beat').disabled).toBe(true)
})

it.each([['beat_plan_kit_changed', 'No matching installed kit'], ['beat_plan_already_published', 'already saved with another variation count'], ['beat_plan_kit_unsupported', 'cannot support prompt planning']])('explains the stable backend error %s', async (code, message) => {
  vi.mocked(api.quoteBeatPrompt).mockRejectedValue(new ApiError(code, 409))
  const node = await mount(); await review(node)
  expect(node.textContent).toContain(message); expect(node.textContent).not.toContain(code)
})

it('keeps each saved plan variation count independent after an uncertain publication', async () => {
  const second = { ...job(), id: '8'.repeat(32) }
  vi.mocked(api.listBeatPromptJobs).mockResolvedValue({ jobs: [job(), second] })
  vi.mocked(api.publishBeatPrompt).mockRejectedValue(new TypeError('offline'))
  const node = await mount()
  button(node, 'Save planned variations (local)').click(); await settle()
  const inputs = node.querySelectorAll<HTMLInputElement>('[name="beat-prompt-count"]'), secondInput = inputs[1]
  if (!secondInput) throw new Error('Missing second plan count')
  secondInput.value = '8'; secondInput.dispatchEvent(new Event('input', { bubbles: true })); await settle()
  expect(inputs[0]?.value).toBe('4')
  const buttons = [...node.querySelectorAll('button')].filter(item => item.textContent === 'Save planned variations (local)')
  buttons[1]?.click(); await settle()
  expect(api.publishBeatPrompt).toHaveBeenLastCalledWith(second.id, { count: 8 }, expect.any(AbortSignal))
})

it('drops an awaited quote if the selected kit identity changes before it returns', async () => {
  let finish: ((value: OpenRouterQuote) => void) | undefined
  vi.mocked(api.quoteBeatPrompt).mockImplementation(() => new Promise(resolve => { finish = resolve }))
  const kits = reactive([beatKit()]), node = await mount({ kits }); await review(node)
  const kit = kits[0]; if (!kit) throw new Error('Missing test kit')
  kit.sha256 = '9'.repeat(64); await settle(); finish?.(quote); await settle()
  expect(node.querySelector('input[type=checkbox]')).toBeNull(); expect(button(node, 'Plan beat').disabled).toBe(true)
})

it('submits exactly the reviewed request once and consumes its approval immediately', async () => {
  const node = await mount(); await fill(node, 'beat-prompt-title', 'Idea'); await review(node); await approve(node)
  button(node, 'Plan beat').click(); button(node, 'Plan beat').click(); await settle()
  expect(api.submitBeatPrompt).toHaveBeenCalledOnce()
  expect(api.submitBeatPrompt).toHaveBeenCalledWith({ prompt: 'Warm jazz', title: 'Idea', kit_id: 'test-kit', kit_manifest_sha256: beatKit().sha256, seed: 4471, quote_id: quote.id, transfers_confirmed: true }, expect.any(AbortSignal))
  expect(node.querySelector('input[type=checkbox]')).toBeNull(); expect(node.textContent).toContain('Queued')
})

it.each(['failed', 'incomplete'])('requires complete saved history after an initial %s history load before paid planning', async state => {
  if (state === 'failed') vi.mocked(api.listBeatPromptJobs).mockRejectedValueOnce(new Error('/private/library/beat-plans'))
  else vi.mocked(api.listBeatPromptJobs).mockResolvedValueOnce({ jobs: [], history_incomplete: true })
  const node = await mount(); await fill(node, 'beat-prompt', 'Warm jazz')
  expect(button(node, 'Review estimate (free)').disabled).toBe(true)
  expect(button(node, 'Plan beat').disabled).toBe(true)
  expect(node.textContent).not.toContain('/private/library'); expect(node.textContent).not.toContain('The provider may have received and charged')
  expect(api.quoteBeatPrompt).not.toHaveBeenCalled(); expect(api.submitBeatPrompt).not.toHaveBeenCalled()
  button(node, 'Refresh plan history').click(); await settle()
  expect(button(node, 'Review estimate (free)').disabled).toBe(false)
  expect(api.quoteBeatPrompt).not.toHaveBeenCalled(); expect(api.submitBeatPrompt).not.toHaveBeenCalled()
})

it('keeps local publication and persisted beat actions available while saved plan history is incomplete', async () => {
  vi.mocked(api.listBeatPromptJobs).mockResolvedValueOnce({ jobs: [job()], history_incomplete: true })
  const onCreated = vi.fn(), onRender = vi.fn(), onOpen = vi.fn(), node = await mount({ onCreated, onRender, onOpen })
  await fill(node, 'beat-prompt', 'Warm jazz')
  expect(button(node, 'Review estimate (free)').disabled).toBe(true)
  expect(button(node, 'Save planned variations (local)').disabled).toBe(false)
  button(node, 'Save planned variations (local)').click(); await settle()
  button(node, 'Render these beats').click(); button(node, 'Edit first beat').click(); await settle()
  expect(onCreated).toHaveBeenCalledWith(saved); expect(onRender).toHaveBeenCalledWith(saved); expect(onOpen).toHaveBeenCalledWith(saved[0]?.id)
  expect(api.submitBeatPrompt).not.toHaveBeenCalled()
})
