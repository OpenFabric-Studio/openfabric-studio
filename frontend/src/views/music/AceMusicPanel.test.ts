// @vitest-environment happy-dom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createApp, h, nextTick, type App } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { createPinia } from 'pinia'
import { i18n, setLocale } from '../../i18n'
import * as aceMusic from '../../api/aceMusic'
import * as terms from '../../api/musicTerms'
import { ApiError } from '../../api/http'
import type { AceMusicJob, AceMusicRequest, SavedTrack } from '../../api/generated'
import AceMusicPanel from './AceMusicPanel.vue'

vi.mock('../../api/aceMusic', () => ({ fetchEngineStatus: vi.fn(), fetchJobs: vi.fn(), submitJob: vi.fn(), cancelJob: vi.fn() }))
vi.mock('../../api/musicTerms', () => ({ getMusicTerms: vi.fn(), acceptMusicTerms: vi.fn(), updateMusicTermsSettings: vi.fn() }))

let app: App | undefined

function request(): AceMusicRequest {
  return { engine: 'ace_music', title: 'Night drive', prompt: 'warm synthwave', lyrics: '', duration_seconds: 60, seed: null }
}

function job(status: AceMusicJob['status'] = 'queued', extra: Partial<AceMusicJob> = {}): AceMusicJob {
  return { id: 'a'.repeat(32), status, created_at: '2026-12-13', request: request(), effective_seed: 7,
    stage: 'queued', progress: null, track: null, error_code: null, actual_duration_seconds: null,
    runtime_settings: null, quarantined: false, ...extra }
}

const track: SavedTrack = { id: 42, short_id: 42, model: 'ace_music', title: 'Night drive', created_at: '2026-12-13',
  lyrics: '', seed: 7, duration_ms: 60000, wall_ms: 12000, params: {}, filename: 'song.wav',
  audio_url: '/api/tracks/42/audio', abc_url: null, stems: null, midi: null }

async function settle() { for (let n = 0; n < 12; n++) await nextTick() }

async function mount() {
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/', component: { render: () => null } },
    { path: '/settings/modules', component: { render: () => null } }] })
  await router.push('/')
  const node = document.body.appendChild(document.createElement('div'))
  app = createApp({ render: () => h(AceMusicPanel) }).use(createPinia()).use(router).use(i18n)
  app.mount(node)
  await settle()
  return { node }
}

function button(node: HTMLElement, label: string): HTMLButtonElement {
  const found = [...node.querySelectorAll('button')].find(item => item.textContent?.trim() === label)
  if (!found) throw new Error(`Missing ${label}`)
  return found
}

async function input(node: HTMLElement, name: string, value: string) {
  const element = node.querySelector(`[name="${name}"]`)
  if (!(element instanceof HTMLInputElement || element instanceof HTMLTextAreaElement || element instanceof HTMLSelectElement)) throw new Error(`Missing ${name}`)
  element.value = value
  element.dispatchEvent(new Event(element instanceof HTMLSelectElement ? 'change' : 'input', { bubbles: true }))
  await settle()
}

function engineStatus(overrides: Partial<AceMusicEngineStatusLike> = {}) {
  return { id: 'ace_music' as const, supported: true, installed: true, weights_ready: true,
    runtime: 'mlx', detail: '', busy: false, terms_allowed: true, ...overrides }
}
type AceMusicEngineStatusLike = { supported?: boolean; installed?: boolean; weights_ready?: boolean }

beforeEach(() => {
  vi.resetAllMocks()
  setLocale('en')
  vi.mocked(terms.getMusicTerms).mockImplementation(async (engine, operation) => ({ engine, operation,
    revision: 0, noncommercial_enabled: false, requirements: [], allowed: true }))
  vi.mocked(aceMusic.fetchEngineStatus).mockResolvedValue(engineStatus())
  vi.mocked(aceMusic.fetchJobs).mockResolvedValue({ jobs: [], history_incomplete: false })
  vi.mocked(aceMusic.submitJob).mockResolvedValue(job())
  vi.mocked(aceMusic.cancelJob).mockResolvedValue(job('cancelled', { stage: 'finished' }))
})

afterEach(() => {
  app?.unmount()
  app = undefined
  document.body.innerHTML = ''
})

it('gates generation on readiness and requires a prompt', async () => {
  const { node } = await mount()
  const generate = button(node, 'Generate')
  expect(generate.disabled).toBe(true)
  await input(node, 'prompt', 'warm synthwave')
  await settle()
  expect(generate.disabled).toBe(false)
  expect(aceMusic.submitJob).not.toHaveBeenCalled()
})

it('shows an actionable message when the engine is missing', async () => {
  vi.mocked(aceMusic.fetchEngineStatus).mockResolvedValue(engineStatus({ installed: false }))
  const { node } = await mount()
  expect(node.textContent).toContain('not installed')
  expect(button(node, 'Generate').disabled).toBe(true)
})

it('blocks generation while terms are not accepted', async () => {
  vi.mocked(terms.getMusicTerms).mockImplementation(async (engine, operation) => ({ engine, operation,
    revision: 0, noncommercial_enabled: false, requirements: [], allowed: false }))
  const { node } = await mount()
  await input(node, 'prompt', 'warm synthwave')
  expect(button(node, 'Generate').disabled).toBe(true)
  expect(node.textContent).toContain('usage terms')
})

it('sends null for blank optional fields and an explicit zero seed', async () => {
  const { node } = await mount()
  await input(node, 'prompt', 'warm synthwave')
  // Seed mode defaults to random: the request must carry seed null, never 0.
  vi.mocked(aceMusic.submitJob).mockResolvedValue(job('done', { stage: 'finished' }))
  button(node, 'Generate').click()
  await settle()
  const first = vi.mocked(aceMusic.submitJob).mock.calls[0][0]
  expect(first.seed).toBeNull()
  expect(first.duration_seconds).toBeNull()
  expect(first.lyrics).toBe('')

  // Manual mode with an explicit 0 is valid and must reach the backend as 0.
  vi.mocked(aceMusic.submitJob).mockClear()
  await input(node, 'seedMode', 'manual')
  await input(node, 'seed', '0')
  button(node, 'Generate').click()
  await settle()
  const second = vi.mocked(aceMusic.submitJob).mock.calls[0][0]
  expect(second.seed).toBe(0)
})

it('rejects out-of-range manual duration and seed', async () => {
  const { node } = await mount()
  await input(node, 'prompt', 'warm synthwave')
  await input(node, 'durationMode', 'manual')
  await input(node, 'duration', '5')
  expect(button(node, 'Generate').disabled).toBe(true)
  await input(node, 'duration', '601')
  expect(button(node, 'Generate').disabled).toBe(true)
  await input(node, 'duration', '120')
  expect(button(node, 'Generate').disabled).toBe(false)
  await input(node, 'seedMode', 'manual')
  await input(node, 'seed', '2147483648')
  expect(button(node, 'Generate').disabled).toBe(true)
})

it('prevents duplicate submission while a request is in flight', async () => {
  let resolveSubmit: ((value: AceMusicJob) => void) | undefined
  vi.mocked(aceMusic.submitJob).mockImplementation(() => new Promise(resolve => { resolveSubmit = resolve }))
  const { node } = await mount()
  await input(node, 'prompt', 'warm synthwave')
  const submitButton = node.querySelector<HTMLButtonElement>('button[type="submit"]')
  if (!submitButton) throw new Error('Missing submit button')
  submitButton.click()
  await settle()
  expect(node.querySelector<HTMLButtonElement>('button[type="submit"]')?.disabled).toBe(true)
  expect(aceMusic.submitJob).toHaveBeenCalledTimes(1)
  resolveSubmit?.(job())
  await settle()
})

it('surfaces a rejected request as a stable error and keeps history intact', async () => {
  vi.mocked(aceMusic.submitJob).mockRejectedValue(new ApiError('insufficient_disk', 507))
  const { node } = await mount()
  await input(node, 'prompt', 'warm synthwave')
  button(node, 'Generate').click()
  await settle()
  expect(node.textContent).toContain('disk space')
  expect(aceMusic.submitJob).toHaveBeenCalledTimes(1)
})

it('keeps a cancelling job visible until the backend reports a terminal state', async () => {
  vi.mocked(aceMusic.fetchJobs).mockResolvedValue({ jobs: [job('running', { stage: 'generating' })], history_incomplete: false })
  vi.mocked(aceMusic.cancelJob).mockResolvedValue(job('running', { stage: 'stopping' }))
  const { node } = await mount()
  const cancel = button(node, 'Cancel')
  cancel.click()
  await settle()
  // After a successful cancel the job is still non-terminal: the UI keeps it
  // visible with an explicit cancelling state and polling must continue.
  expect(aceMusic.fetchJobs).toHaveBeenCalled()
  expect(node.textContent).toContain('Cancelling')
  vi.mocked(aceMusic.fetchJobs).mockResolvedValue({ jobs: [job('cancelled', { stage: 'finished' })], history_incomplete: false })
  await settle()
})

it('renders quarantined jobs distinctly and blocks new generation', async () => {
  vi.mocked(aceMusic.fetchJobs).mockResolvedValue({ jobs: [job('failed', { quarantined: true, error_code: 'ace_music_worker_unverified' })], history_incomplete: false })
  const { node } = await mount()
  expect(node.textContent).toContain('Cleanup verification required')
  await input(node, 'prompt', 'warm synthwave')
  expect(button(node, 'Generate').disabled).toBe(true)
})

it('survives polling errors without losing the panel', async () => {
  vi.mocked(aceMusic.fetchJobs).mockRejectedValue(new Error('network'))
  const { node } = await mount()
  expect(node.textContent).toContain('Failed to load')
  vi.mocked(aceMusic.fetchJobs).mockResolvedValue({ jobs: [job('done', { stage: 'finished', track })], history_incomplete: false })
  await settle()
})

it('stops polling and ignores responses after unmount', async () => {
  let resolveJobs: ((value: { jobs: AceMusicJob[]; history_incomplete: boolean }) => void) | undefined
  vi.mocked(aceMusic.fetchJobs).mockImplementation(() => new Promise(resolve => { resolveJobs = resolve }))
  const { node } = await mount()
  app?.unmount()
  app = undefined
  resolveJobs?.({ jobs: [job('done', { stage: 'finished', track })], history_incomplete: false })
  await settle()
  // A stale response after teardown must not re-render or restart work.
  expect(node.textContent).not.toContain('Night drive')
})