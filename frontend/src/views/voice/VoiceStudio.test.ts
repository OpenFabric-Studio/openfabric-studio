// @vitest-environment happy-dom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createApp, nextTick, type App } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import VoiceClonePage from './VoiceClonePage.vue'
import * as api from '../../api/voices'
import { i18n, setLocale } from '../../i18n'
import { voiceProfile } from './voiceTestFixtures'
vi.mock('../../api/voices', async original => ({ ...await original<typeof import('../../api/voices')>(), createVoice: vi.fn(), startVoiceComparison: vi.fn(), uploadRecordings: vi.fn(), listVoices: vi.fn(), getVoicePreparation: vi.fn(), voiceSeparationOptions: vi.fn(), listVoiceTrialSources: vi.fn(), listVoiceComparisons: vi.fn() }))
vi.mock('../../api/voiceProfiles', () => ({ listSpeechVoiceProfiles: vi.fn().mockResolvedValue([]), getSpeechCloneEngine: vi.fn().mockRejectedValue(new Error('Unavailable in test')), createSpeechVoiceProfile: vi.fn(), deleteSpeechVoiceProfile: vi.fn(), startSpeechCloneTrial: vi.fn() }))
vi.mock('../../api/audiobooks', () => ({ listAudiobooks: vi.fn().mockResolvedValue([]), listAudiobookJobs: vi.fn().mockResolvedValue([]), createAudiobook: vi.fn(), retryAudiobook: vi.fn(), audiobookExportUrl: (id: string) => `/api/audiobooks/${id}/export`, audiobookChapterAudioUrl: (id: string, chapter: number) => `/api/audiobooks/${id}/chapters/${chapter}/audio` }))
let app: App | undefined
beforeEach(() => {
  setLocale('en'); vi.mocked(api.listVoices).mockResolvedValue([voiceProfile()]); vi.mocked(api.getVoicePreparation).mockResolvedValue({ status: 'idle' }); vi.mocked(api.voiceSeparationOptions).mockResolvedValue([]); vi.mocked(api.listVoiceTrialSources).mockResolvedValue([]); vi.mocked(api.listVoiceComparisons).mockResolvedValue([])
})
afterEach(() => { app?.unmount(); app = undefined; document.body.replaceChildren(); vi.clearAllMocks() })
async function settle() { for (let i = 0; i < 12; i++) await nextTick(); await new Promise(resolve => setTimeout(resolve, 0)); await nextTick() }
async function mount(query = '') {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/voice-clone', component: { render: () => null } }] })
  await router.push(`/voice-clone${query}`); await router.isReady()
  app = createApp(VoiceClonePage); app.use(i18n).use(router)
  const container = document.createElement('div'); document.body.append(container); app.mount(container); await settle()
  return { container, router }
}
async function click(container: HTMLElement, label: string) {
  const button = container.querySelector(`[aria-label="${label}"]`) ?? [...container.querySelectorAll('button')].find(item => item.textContent?.trim() === label)
  if (!(button instanceof HTMLButtonElement)) throw new Error(`Missing ${label}`)
  button.click(); await settle()
}
it('keeps a new singing voice draft when switching modes', async () => {
  const { container } = await mount()
  await click(container, 'New voice')
  const name = container.querySelector('[data-singing-name]')
  if (!(name instanceof HTMLInputElement)) throw new Error('Missing singing name')
  name.value = 'Unfinished singer'; name.dispatchEvent(new Event('input', { bubbles: true })); await settle()
  await click(container, 'Speech'); await click(container, 'Singing')
  expect(container.querySelector('[data-singing-name]')).toBe(name)
  expect(name.value).toBe('Unfinished singer')
})
it('validates mode and stage queries and restores deliberate navigation with Back', async () => {
  const { container, router } = await mount('?mode=unknown&stage=oops&voice=missing')
  expect(container.querySelector('[aria-label="Singing"]')?.getAttribute('aria-selected')).toBe('true')
  expect(container.querySelector('[aria-label="Sources"]')?.getAttribute('aria-selected')).toBe('true')
  await click(container, 'Train'); await click(container, 'Speech')
  expect(router.currentRoute.value.query.mode).toBe('speech')
  router.back(); await new Promise(resolve => setTimeout(resolve, 0)); await settle()
  expect(container.querySelector('[aria-label="Singing"]')?.getAttribute('aria-selected')).toBe('true')
  expect(container.querySelector('[aria-label="Train"]')?.getAttribute('aria-selected')).toBe('true')
})
it('opens an existing voice and requested stage from a bookmarked route', async () => {
  const second = { ...voiceProfile('abcdef1234567890abcdef1234567890'), name: 'Other singer' }
  vi.mocked(api.listVoices).mockResolvedValue([voiceProfile(), second])
  const { container } = await mount(`?voice=${second.id}&stage=coverage`)
  expect(container.querySelector('[data-singing-heading]')?.textContent).toBe('Other singer')
  expect(container.querySelector('[aria-label="Coverage"]')?.getAttribute('aria-selected')).toBe('true')
})

it('shows a source upload still running after changing modes', async () => {
  let finish: ((value: Awaited<ReturnType<typeof api.uploadRecordings>>) => void) | undefined
  vi.mocked(api.uploadRecordings).mockReturnValue(new Promise(resolve => { finish = resolve }))
  const { container } = await mount()
  const picker = container.querySelector('input[type=file]')
  if (!(picker instanceof HTMLInputElement)) throw new Error('Missing source picker')
  Object.defineProperty(picker, 'files', { configurable: true, value: [new File(['audio'], 'source.wav', { type: 'audio/wav' })] })
  picker.dispatchEvent(new Event('change', { bubbles: true })); await settle()
  await click(container, 'Speech')
  const activity = [...container.querySelectorAll('button')].find(item => item.textContent?.includes('Saving source files'))
  expect(activity).toBeDefined()
  if (!finish) throw new Error('Missing upload completion')
  finish({ voice: voiceProfile(), saved: ['source.wav'], skipped: [] }); await settle()
  expect([...container.querySelectorAll('button')].some(item => item.textContent?.includes('Saving source files'))).toBe(false)
})

it('replaces the new-voice bookmark with the created voice after uploading', async () => {
  vi.mocked(api.createVoice).mockResolvedValue(voiceProfile())
  vi.mocked(api.uploadRecordings).mockResolvedValue({ voice: voiceProfile(), saved: ['first.wav'], skipped: [] })
  const { container, router } = await mount()
  await click(container, 'New voice')
  const picker = container.querySelector('input[type=file]')
  if (!(picker instanceof HTMLInputElement)) throw new Error('Missing source picker')
  Object.defineProperty(picker, 'files', { configurable: true, value: [new File(['audio'], 'first.wav')] })
  picker.dispatchEvent(new Event('change', { bubbles: true })); await settle()
  expect(router.currentRoute.value.query.voice).toBe(voiceProfile().id)
})
it('restores Sources when going Back to an initial route with no stage', async () => {
  const { container, router } = await mount()
  await click(container, 'Train'); router.back(); await settle()
  expect(container.querySelector('[aria-label="Sources"]')?.getAttribute('aria-selected')).toBe('true')
})
it('opens a newly selected voice at its running coverage job', async () => {
  const second = { ...voiceProfile('abcdef1234567890abcdef1234567890'), name: 'Other singer', usable: true, status: 'ready' as const }
  vi.mocked(api.listVoices).mockResolvedValue([voiceProfile(), second])
  vi.mocked(api.getVoicePreparation).mockImplementation(async id => id === second.id ? { status: 'running', operation: 'coverage' } : { status: 'idle' })
  const { container } = await mount()
  const pick = [...container.querySelectorAll('button')].find(item => item.textContent?.includes('Other singer'))
  if (!pick) throw new Error('Missing other singer')
  pick.click(); await settle()
  expect(container.querySelector('[aria-label="Coverage"]')?.getAttribute('aria-selected')).toBe('true')
})
it('keeps mode-tab focus when a singing confirmation closes during mode navigation', async () => {
  const { container, router } = await mount()
  const opener = [...container.querySelectorAll('button')].find(item => item.textContent?.trim() === 'Delete voice')
  if (!opener) throw new Error('Missing delete opener')
  opener.focus(); opener.click(); await settle()
  const tab = container.querySelector('[aria-label="Speech"]')
  if (!(tab instanceof HTMLButtonElement)) throw new Error('Missing Speech tab')
  tab.focus(); await router.push({ query: { mode: 'speech' } }); await settle()
  expect(document.querySelector('[role="dialog"]')).toBeNull()
  expect(document.activeElement).toBe(tab)
})
it('announces a pending comparison after switching modes', async () => {
  const singer = { ...voiceProfile(), usable: true, status: 'ready' as const }
  vi.mocked(api.listVoices).mockResolvedValue([singer])
  vi.mocked(api.listVoiceTrialSources).mockResolvedValue([{ id: 'abcdef1234567890abcdef1234567890', filename: 'held-out.wav', duration_sec: 20 }])
  vi.mocked(api.voiceSeparationOptions).mockResolvedValue([{ id: 'fast', available: true }])
  let complete: ((value: Awaited<ReturnType<typeof api.startVoiceComparison>>) => void) | undefined
  vi.mocked(api.startVoiceComparison).mockReturnValue(new Promise(resolve => { complete = resolve }))
  const { container } = await mount()
  await click(container, 'Compare'); await click(container, 'Run comparison'); await click(container, 'Speech')
  expect(container.textContent).toContain('Singing comparison in progress')
  if (!complete) throw new Error('Missing comparison response')
  complete({ id: 'comparison-1', voice_id: singer.id, status: 'done', source_filename: 'held-out.wav', request: { source_id: 'abcdef1234567890abcdef1234567890', model_ids: ['base'] }, trials: [] }); await settle()
})

it('pauses the published reference when Singing becomes hidden', async () => {
  vi.mocked(api.listVoices).mockResolvedValue([{ ...voiceProfile(), usable: true, status: 'ready' }])
  const { container } = await mount()
  const audio = container.querySelector('audio')
  if (!audio) throw new Error('Missing published reference player')
  const pause = vi.spyOn(audio, 'pause').mockImplementation(() => undefined)
  await click(container, 'Speech')
  expect(pause).toHaveBeenCalledTimes(1)
})

it('restores the library selection when going Back from a new voice draft', async () => {
  const { container, router } = await mount()
  await click(container, 'New voice'); router.back(); await settle()
  expect(container.querySelector('[data-singing-heading]')?.textContent).toBe('My voice')
})
it('moves dialog focus to the visible mode tab when Back hides Singing', async () => {
  const { container, router } = await mount('?mode=speech')
  await click(container, 'Singing'); await click(container, 'Delete voice')
  const cancel = document.querySelector('[role="dialog"] button')
  if (!(cancel instanceof HTMLButtonElement)) throw new Error('Missing Cancel')
  cancel.focus(); router.back(); await settle()
  expect(document.activeElement).toBe(container.querySelector('[aria-label="Speech"]'))
})

it('does not let keyboard navigation focus a replacement workspace after teardown', async () => {
  const { container } = await mount()
  const tab = container.querySelector('[aria-label="Singing"]')
  if (!(tab instanceof HTMLButtonElement)) throw new Error('Missing Singing tab')
  tab.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))
  app?.unmount(); app = undefined
  const replacement = document.createElement('button'); replacement.id = 'studio-tab-speech'; document.body.append(replacement)
  await settle()
  expect(document.activeElement).not.toBe(replacement)
})
