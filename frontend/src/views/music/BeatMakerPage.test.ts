// @vitest-environment happy-dom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createApp, nextTick, type App } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { i18n, setLocale } from '../../i18n'
import { ApiError } from '../../api/http'
import * as api from '../../api/beats'
import * as prompts from '../../api/beatPrompt'
import * as provider from '../../api/openrouter'
import type { BeatDocument } from '../../api/generated'
import { beatDocument, beatJob, beatKit } from './beatTestFixtures'
import BeatMakerPage from './BeatMakerPage.vue'
import { pendingAceSongSource, pendingMusicConditioning } from '../../composables/generationDrafts'

vi.mock('../../api/beats', async original => ({ ...await original<typeof import('../../api/beats')>(), listBeats: vi.fn(), listBeatKits: vi.fn(), getBeat: vi.fn(), getBeatRevision: vi.fn(), publishBeatProject: vi.fn(), listBeatJobs: vi.fn(), listBeatRenders: vi.fn(), listBeatRevisions: vi.fn(), createBeat: vi.fn(), createEasyBeats: vi.fn(), saveBeat: vi.fn(), varyBeat: vi.fn(), humanizeBeat: vi.fn(), restoreBeat: vi.fn(), previewBeatStorage: vi.fn(), renderBeat: vi.fn(), cancelBeatJob: vi.fn(), removeBeat: vi.fn(), removeBeatRender: vi.fn(), retryBeatSave: vi.fn(), importBeatKit: vi.fn() }))
vi.mock('../../api/beatPrompt', () => ({ listBeatPromptJobs: vi.fn(), quoteBeatPrompt: vi.fn(), submitBeatPrompt: vi.fn(), publishBeatPrompt: vi.fn() }))
vi.mock('../../api/openrouter', () => ({ getProviderStatus: vi.fn(), getProviderCatalog: vi.fn(), refreshProviderCatalog: vi.fn() }))
let app: App | undefined
beforeEach(() => {
  pendingAceSongSource.value = null; pendingMusicConditioning.value = null
  vi.clearAllMocks(); vi.useFakeTimers(); vi.setSystemTime(new Date('2026-10-17T12:00:20Z')); localStorage.clear(); setLocale('en')
  const doc = beatDocument()
  vi.mocked(provider.getProviderStatus).mockResolvedValue({ enabled: false, credential_configured: false })
  vi.mocked(provider.getProviderCatalog).mockResolvedValue({ models: [], fingerprint: 'a'.repeat(64), fetched_at: '2026-11-03', expires_at: 99999999999 })
  vi.mocked(prompts.listBeatPromptJobs).mockResolvedValue({ jobs: [] })
  vi.mocked(api.listBeats).mockResolvedValue({ documents: [{ id: doc.id, revision: doc.revision, title: doc.title, bpm: doc.bpm, updated_at: '2026-10-17T12:00:00Z' }] })
  vi.mocked(api.listBeatKits).mockResolvedValue({ kits: [beatKit()] })
  vi.mocked(api.getBeat).mockResolvedValue(doc)
  vi.mocked(api.listBeatJobs).mockResolvedValue({ jobs: [] }); vi.mocked(api.listBeatRenders).mockResolvedValue({ jobs: [] })
  vi.mocked(api.listBeatRevisions).mockResolvedValue({ revisions: [{ revision: 0, document_sha256: 'c'.repeat(64), title: doc.title, created_at: '2026-10-17T12:00:00Z' }] })
  vi.mocked(api.saveBeat).mockImplementation(async (_id, request) => ({ ...request.document, revision: request.expected_revision + 1 }))
  vi.mocked(api.previewBeatStorage).mockResolvedValue({ output_bytes: 1000, temporary_bytes: 2000, required_free_bytes: 3000, free_bytes: 4000, can_start: true, frames: 96000, duration_sec: 2 })
  vi.mocked(api.renderBeat).mockImplementation(async (_id, request) => beatJob({ request }))
})
afterEach(() => { app?.unmount(); app = undefined; document.body.replaceChildren(); vi.clearAllTimers(); vi.useRealTimers() })
async function settle() { for (let i = 0; i < 12; i++) await nextTick() }
async function mount(props: { beatId?: string; revision?: string } = {}) { const node = document.body.appendChild(document.createElement('div')); const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: { render: () => null } }, { path: '/:pathMatch(.*)*', component: { render: () => null } }] }); await router.push('/'); app = createApp(BeatMakerPage, props).use(i18n).use(router); app.mount(node); await settle(); return node }
async function advanced(node: HTMLElement) { button(node, 'Advanced').click(); await settle() }
function button(node: HTMLElement, text: string) { const result = [...node.querySelectorAll('button')].find(value => value.textContent?.trim() === text); if (!result) throw new Error(`Missing ${text}`); return result }
function step(node: HTMLElement) { const result = node.querySelector<HTMLButtonElement>('[aria-label="Drum 1, step 1"]'); if (!result) throw new Error('Missing step'); return result }

it('loads a saved beat and grid without rendering or starting a model', async () => {
  const node = await mount(); await advanced(node)
  expect(node.querySelector('h2')?.textContent).toBe('Beat Maker'); expect(node.querySelectorAll('table button')).toHaveLength(128)
  expect(step(node).getAttribute('aria-pressed')).toBe('false')
  expect(api.previewBeatStorage).not.toHaveBeenCalled(); expect(api.renderBeat).not.toHaveBeenCalled()
})
it('opens a pinned editor revision without overwriting the current saved beat', async () => {
  const current = { ...beatDocument(), revision: 3, title: 'Current arrangement' }
  vi.mocked(api.getBeat).mockResolvedValue(current)
  vi.mocked(api.getBeatRevision).mockResolvedValue({ ...beatDocument(), title: 'Pinned arrangement' })
  const node = await mount({ beatId: current.id, revision: '0' }); await advanced(node)
  expect(api.getBeatRevision).toHaveBeenCalledWith(current.id, 0, expect.any(AbortSignal))
  expect(node.querySelector<HTMLInputElement>('input[maxlength="120"]')?.value).toBe('Current arrangement')
  expect(api.saveBeat).not.toHaveBeenCalled()
  button(node, 'Use pinned revision as a new draft').click(); await settle()
  expect(node.querySelector<HTMLInputElement>('input[maxlength="120"]')?.value).toBe('Pinned arrangement')
  button(node, 'Save beat').click(); await settle()
  expect(api.saveBeat).toHaveBeenCalledWith(current.id, expect.objectContaining({ expected_revision: 3, document: expect.objectContaining({ revision: 3, title: 'Pinned arrangement' }) }), expect.any(AbortSignal))
})
it('prepares an editor project only from a completed full render and does not show a finished ETA', async () => {
  const job = beatJob({ status: 'done', finished_at: '2026-10-17T12:00:10Z' })
  vi.mocked(api.listBeatRenders).mockResolvedValue({ jobs: [job] })
  vi.mocked(api.publishBeatProject).mockResolvedValue({ project_id: 17, provenance: { workflow: 'beat', workflow_id: job.beat_id, workflow_revision: job.beat_revision, source_manifest_sha256: 'f'.repeat(64) } })
  const node = await mount()
  expect(node.textContent).not.toContain('ETA available after measured progress')
  button(node, 'Prepare editor project').click(); await settle()
  expect(api.publishBeatProject).toHaveBeenCalledWith(job.id, job.beat_id, job.beat_revision, expect.any(AbortSignal))
  expect(node.querySelector('a[href="/editor/17"]')?.textContent).toBe('Open in editor')
  expect(api.renderBeat).not.toHaveBeenCalled()
})
it('edits a step, retains a browser draft and saves a revision before rendering', async () => {
  const node = await mount(); await advanced(node); step(node).click(); await settle()
  expect(step(node).getAttribute('aria-pressed')).toBe('true'); expect(node.textContent).toContain('Unsaved changes')
  expect(button(node, 'Prepare full beat').disabled).toBe(true)
  expect(localStorage.getItem(`openfabric-beat-draft:${beatDocument().id}`)).toContain('"index":0')
  button(node, 'Save beat').click(); await settle()
  expect(api.saveBeat).toHaveBeenCalledWith(beatDocument().id, expect.objectContaining({ expected_revision: 0, document: expect.objectContaining({ revision: 0 }) }), expect.any(AbortSignal))
  expect(node.textContent).toContain('Saved revision 1'); expect(button(node, 'Prepare full beat').disabled).toBe(false)
})
it('recovers a validated local draft before replacing browser storage', async () => {
  const doc = beatDocument(); doc.title = 'Recovered idea'
  localStorage.setItem(`openfabric-beat-draft:${doc.id}`, JSON.stringify(doc))
  const node = await mount(); await advanced(node)
  expect(node.textContent).toContain('Recovered your unsaved local draft')
  expect(node.querySelector<HTMLInputElement>('input[maxlength="120"]')?.value).toBe('Recovered idea')
  expect(button(node, 'Save beat').disabled).toBe(false); expect(api.saveBeat).not.toHaveBeenCalled()
})
it('preserves a conflicted draft and never renders unsaved changes', async () => {
  vi.mocked(api.saveBeat).mockRejectedValueOnce(new ApiError('beat_revision_conflict', 409))
  const node = await mount(); await advanced(node); step(node).click(); await settle(); button(node, 'Save beat').click(); await settle()
  expect(node.textContent).toContain('changed in another window'); expect(step(node).getAttribute('aria-pressed')).toBe('true')
  expect(button(node, 'Prepare full beat').disabled).toBe(true); expect(api.renderBeat).not.toHaveBeenCalled()
})
it('requires explicit space review and a second action to submit the exact revision', async () => {
  const node = await mount(); await advanced(node); button(node, 'Prepare full beat').click(); await settle()
  expect(api.previewBeatStorage).toHaveBeenCalledWith(beatDocument().id, expect.objectContaining({ expected_revision: 0, mode: 'full' }), expect.any(AbortSignal))
  expect(api.renderBeat).not.toHaveBeenCalled(); button(node, 'Render reviewed beat').click(); await settle()
  const reviewed = vi.mocked(api.previewBeatStorage).mock.calls[0]?.[1]
  expect(api.renderBeat).toHaveBeenCalledWith(beatDocument().id, reviewed, expect.any(AbortSignal))
  expect(node.textContent).toContain('Rendering continues when you leave this page')
})
it('invalidates space review when MIDI settings change', async () => {
  const node = await mount(); await advanced(node); button(node, 'Prepare full beat').click(); await settle()
  const checkbox = [...node.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')].find(input => input.parentElement?.textContent?.includes('Approximate MIDI'))
  checkbox?.click(); await settle()
  expect([...node.querySelectorAll('button')].some(item => item.textContent === 'Render reviewed beat')).toBe(false)
  expect(api.renderBeat).not.toHaveBeenCalled()
})
it('reattaches and cancels an existing render while displaying measured time and ETA', async () => {
  vi.mocked(api.listBeatRenders).mockResolvedValue({ jobs: [beatJob()] })
  vi.mocked(api.cancelBeatJob).mockResolvedValue(beatJob({ status: 'cancelled', phase: 'cancelled' }))
  const node = await mount(); expect(node.textContent).toContain('20s elapsed'); expect(node.textContent).toContain('Rendering ETA: ~20s')
  button(node, 'Cancel render').click(); await settle(); expect(api.cancelBeatJob).toHaveBeenCalledWith(beatJob().id, expect.any(AbortSignal))
  expect(api.renderBeat).not.toHaveBeenCalled()
})
it('aborts a late document load on teardown and never starts background polling afterwards', async () => {
  let finish: ((value: BeatDocument) => void) | undefined
  vi.mocked(api.getBeat).mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
  const node = await mount(); expect(node.textContent).toContain('Loading saved beats')
  const signal = vi.mocked(api.getBeat).mock.calls[0]?.[1]
  app?.unmount(); app = undefined; expect(signal?.aborted).toBe(true)
  finish?.(beatDocument()); await settle(); await vi.advanceTimersByTimeAsync(5000)
  expect(api.listBeatRenders).toHaveBeenCalledTimes(1); expect(api.renderBeat).not.toHaveBeenCalled()
})

it('retains hits outside a smaller grid until the user explicitly removes them', async () => {
  const doc = beatDocument(), pattern = doc.patterns[0], lane = pattern?.lanes[0]
  if (!pattern || !lane) throw new Error('Missing fixture pattern')
  pattern.bars = 2; lane.steps = [{ index: 20 }]
  vi.mocked(api.getBeat).mockResolvedValue(doc)
  const node = await mount(); await advanced(node)
  const select = [...node.querySelectorAll<HTMLSelectElement>('select')].find(input => input.parentElement?.textContent?.trim().startsWith('Bars'))
  if (!select) throw new Error('Missing bar selector')
  select.value = '1'; select.dispatchEvent(new Event('change')); await settle()
  expect(localStorage.getItem(`openfabric-beat-draft:${doc.id}`)).toContain('"index":20')
  expect(button(node, 'Save beat').disabled).toBe(true)
  button(node, 'Remove 1 hits outside the new grid').click(); await settle()
  expect(localStorage.getItem(`openfabric-beat-draft:${doc.id}`)).not.toContain('"index":20')
  expect(button(node, 'Save beat').disabled).toBe(false)
})

it('hands a completed full render to the ACE source queue without approving storage or starting work', async () => {
  const doc = beatDocument(), render = beatJob()
  const job = beatJob({ status: 'done', manifest: { schema_version: 1, render_id: render.id, beat_id: doc.id, beat_revision: doc.revision, seed: doc.seed, renderer_version: 'test-v1', algorithm_version: 'test-v1', peak: 1.2, musical_frames: 96000, document_sha256: 'a'.repeat(64), events_sha256: 'b'.repeat(64), kit_manifest_sha256: doc.kit_manifest_sha256, sample_rate_hz: 48000, channels: 2, frames: 103200, artifacts: [{ id: 'c'.repeat(32), kind: 'mix', filename: 'mix.wav', sha256: 'd'.repeat(64), byte_size: 1000, media_type: 'audio/wav' }], warnings: ['beat_peak_over_one'], track_id: 1 } })
  vi.mocked(api.listBeatRenders).mockResolvedValue({ jobs: [job] })
  const node = await mount(), link = [...node.querySelectorAll('a')].find(value => value.textContent === 'Build a song from audio')
  if (!link) throw new Error('Missing song handoff')
  link.click(); await settle()
  expect(link.getAttribute('href')).toBe('/music/queue')
  expect(node.textContent).toContain('Download mix.wav')
  expect(node.textContent).toContain('Audio ready · 2.15s. Press Play to listen.')
  expect(node.querySelector('audio')?.getAttribute('preload')).toBe('none')
  expect(node.textContent).toContain('Render details')
  expect(node.textContent).toContain('This mix exceeds full scale')
  expect(node.textContent).toContain('The mix exceeds full scale.')
  button(node, 'Use as an audio reference').click(); await settle()
  expect(pendingMusicConditioning.value?.source).toEqual({ kind: 'beat_render', beat_id: doc.id, beat_revision: doc.revision, render_id: job.id, sha256: 'd'.repeat(64) })
  expect(pendingAceSongSource.value?.source).toEqual({ kind: 'beat_render', beat_id: doc.id, beat_revision: doc.revision, render_id: job.id, sha256: 'd'.repeat(64) })
  expect(api.renderBeat).not.toHaveBeenCalled(); expect(api.previewBeatStorage).not.toHaveBeenCalled()
})

it('shows a waiting bar for a queued render and can remove a finished one', async () => {
  const queued = beatJob({ status: 'queued', phase: 'queued', progress_frames: null, total_frames: null, started_at: null })
  vi.mocked(api.listBeatRenders).mockResolvedValue({ jobs: [queued] })
  const node = await mount()
  expect(node.querySelector('.progress-indeterminate')).toBeTruthy()
  expect(node.textContent).toContain('Waiting to start')
  const finished = beatJob({ status: 'done', phase: 'done' })
  vi.mocked(api.listBeatRenders).mockResolvedValue({ jobs: [finished] })
  vi.mocked(api.removeBeatRender).mockResolvedValue({ render_id: finished.id, removed: true })
  button(node, 'Refresh').click(); await settle()
  button(node, 'Remove render').click(); await settle()
  expect(api.removeBeatRender).toHaveBeenCalledWith(finished.id, expect.any(AbortSignal))
  const doc = beatDocument()
  vi.mocked(api.removeBeat).mockResolvedValue({ beat_id: doc.id, removed: true })
  vi.mocked(api.listBeats).mockResolvedValue({ documents: [] })
  button(node, 'Remove').click(); await settle()
  expect(api.removeBeat).toHaveBeenCalledWith(doc.id, doc.revision, expect.any(AbortSignal))
})

it('creates several easy variations and keeps the saved-beat list paged', async () => {
  const doc = beatDocument()
  const documents = Array.from({ length: 6 }, (_, index) => ({ id: index === 0 ? doc.id : (index + 1).toString(16).repeat(32).slice(0, 32), revision: 0, title: `Listed ${index + 1}`, bpm: 120, updated_at: '2026-10-17T12:00:00Z' }))
  vi.mocked(api.listBeats).mockResolvedValue({ documents })
  vi.mocked(api.createEasyBeats).mockResolvedValue({ documents: [{ id: doc.id, revision: 1, title: 'Idea 1', bpm: 96, updated_at: '2026-10-17T12:00:00Z' }] })
  const node = await mount()
  expect(node.querySelector('table')).toBeNull()
  expect(button(node, 'Create variations').disabled).toBe(false)
  expect(button(node, 'Medium').getAttribute('aria-pressed')).toBe('true')
  expect(button(node, 'Fast').disabled).toBe(false)
  button(node, 'Fast').click(); button(node, 'Swing').click(); await settle()
  expect(button(node, 'Fast').getAttribute('aria-pressed')).toBe('true')
  expect(button(node, 'Swing').getAttribute('aria-pressed')).toBe('true')
  expect(node.textContent).toContain('Listed 1')
  expect(node.textContent).not.toContain('Listed 6')
  expect(node.textContent).not.toContain('Revision')
  button(node, 'Details').click(); await settle()
  expect(node.textContent).toContain('Revision')
  button(node, '2').click(); await settle()
  expect(node.textContent).toContain('Listed 6')
  const count = node.querySelector<HTMLInputElement>('input[type="number"]')
  if (!count) throw new Error('Missing variation count')
  count.value = '3'; count.dispatchEvent(new Event('input')); await settle()
  button(node, '16 bars').click(); await settle()
  button(node, 'Create variations').click(); await settle()
  expect(api.createEasyBeats).toHaveBeenCalledWith(expect.objectContaining({ title: 'Beat', count: 3, bars: 16, bpm: 104, swing: 0.62, style: 'hiphop' }), expect.any(AbortSignal))
  vi.mocked(api.listBeats).mockResolvedValue({ documents: documents.map(item => item.id === doc.id ? { ...item, revision: 1 } : item) })
  button(node, 'Render these beats').click(); await settle()
  expect(api.previewBeatStorage).toHaveBeenCalledWith(doc.id, expect.objectContaining({ expected_revision: 1, mode: 'full' }), expect.any(AbortSignal))
  expect(api.renderBeat).toHaveBeenCalledWith(doc.id, expect.any(Object), expect.any(AbortSignal))
  expect(node.textContent).toContain('50% rendered')
  const region = [...node.querySelectorAll('select')].find(item => [...item.options].some(option => option.text === 'Japan'))
  if (!region) throw new Error('Missing region')
  region.value = 'japan'; region.dispatchEvent(new Event('change')); await settle()
  button(node, 'Create variations').click(); await settle()
  expect(api.createEasyBeats).toHaveBeenLastCalledWith(expect.objectContaining({ region: 'japan' }), expect.any(AbortSignal))
})

it('keeps a dirty open beat when Remove is used from the library', async () => {
  const node = await mount(); await advanced(node)
  const title = node.querySelector<HTMLInputElement>('input[maxlength="120"]')
  if (!title) throw new Error('Missing title')
  title.value = 'Changed live'; title.dispatchEvent(new Event('input')); await settle()
  expect(button(node, 'Remove').disabled).toBe(true)
  expect(button(node, 'Remove beat').disabled).toBe(true)
  expect(button(node, 'Render audio').disabled).toBe(true)
  expect(api.removeBeat).not.toHaveBeenCalled()
})

it('keeps create variations available while an unsaved draft is open', async () => {
  const doc = beatDocument(); doc.title = 'Recovered idea'
  localStorage.setItem(`openfabric-beat-draft:${doc.id}`, JSON.stringify(doc))
  vi.mocked(api.createEasyBeats).mockResolvedValue({ documents: [{ id: doc.id, revision: doc.revision, title: doc.title, bpm: doc.bpm, updated_at: '2026-10-17T12:00:00Z' }] })
  const node = await mount()
  expect(button(node, 'Create variations').disabled).toBe(false)
  button(node, 'Create variations').click(); await settle()
  expect(api.createEasyBeats).toHaveBeenCalled()
  await advanced(node)
  expect(node.querySelector<HTMLInputElement>('input[maxlength="120"]')?.value).toBe('Recovered idea')
})

it('renders a saved beat directly in Easy mode after reopening without creating another variation', async () => {
  const node = await mount(), doc = beatDocument()
  expect(node.textContent).toContain('Pattern saved. Render audio to listen.')
  button(node, 'Render audio').click(); await settle()
  expect(api.createEasyBeats).not.toHaveBeenCalled()
  expect(api.previewBeatStorage).toHaveBeenCalledWith(doc.id, expect.objectContaining({beat_id: doc.id, expected_revision: doc.revision, mode: 'full'}), expect.any(AbortSignal))
  const reviewed = vi.mocked(api.previewBeatStorage).mock.calls[0]?.[1]
  expect(api.renderBeat).toHaveBeenCalledWith(doc.id, reviewed, expect.any(AbortSignal))
  expect(button(node, 'Easy').getAttribute('aria-pressed')).toBe('true')
  expect(button(node, 'Render audio').disabled).toBe(true)
})

it('continues observing accepted renders when a later item in the batch fails', async () => {
  const doc = beatDocument(), first = {id: doc.id, revision: doc.revision, title: doc.title, bpm: doc.bpm, updated_at: '2026-10-17T12:00:00Z'}
  const second = {...first, id: 'b'.repeat(32), title: 'Second rhythm'}
  vi.mocked(api.createEasyBeats).mockResolvedValue({documents: [first, second]})
  vi.mocked(api.listBeats).mockResolvedValue({documents: [first, second]})
  const node = await mount()
  button(node, 'Create variations').click(); await settle()
  vi.mocked(api.renderBeat).mockResolvedValueOnce(beatJob({status: 'queued', phase: 'queued'})).mockRejectedValueOnce(new ApiError('beat_queue_full', 409))
  button(node, 'Render these beats').click(); await settle()
  expect(api.renderBeat).toHaveBeenCalledTimes(2)
  const reads = vi.mocked(api.listBeatRenders).mock.calls.length
  vi.mocked(api.listBeatRenders).mockResolvedValue({jobs: [beatJob({status: 'done', phase: 'done'})]})
  await vi.advanceTimersByTimeAsync(1600); await settle()
  expect(api.listBeatRenders).toHaveBeenCalledTimes(reads + 1)
  expect(node.textContent).toContain('Queued 1 of 2.')
})

it('checks saved history after an uncertain render response without submitting it again', async () => {
  const doc = beatDocument()
  vi.mocked(api.createEasyBeats).mockResolvedValue({documents: [{id: doc.id, revision: doc.revision, title: doc.title, bpm: doc.bpm, updated_at: '2026-10-17T12:00:00Z'}]})
  const node = await mount()
  button(node, 'Create variations').click(); await settle()
  const reads = vi.mocked(api.listBeatRenders).mock.calls.length
  vi.mocked(api.renderBeat).mockRejectedValueOnce(new ApiError('Invalid response from server', 200))
  vi.mocked(api.listBeatRenders).mockResolvedValue({jobs: [beatJob({status: 'queued', phase: 'queued'})]})
  button(node, 'Render these beats').click(); await settle()
  expect(api.renderBeat).toHaveBeenCalledTimes(1)
  expect(api.listBeatRenders).toHaveBeenCalledTimes(reads + 1)
  expect(node.textContent).toContain('Cancel render')
  expect(node.textContent).toContain('Could not confirm the render')
})

it('adds published prompt beats without replacing an unsaved editor draft', async () => {
  const doc = beatDocument(), edited = { ...doc, title: 'Keep this draft' }, planned = { ...doc, id: '7'.repeat(32), title: 'AI planned groove' }
  localStorage.setItem(`openfabric-beat-draft:${doc.id}`, JSON.stringify(edited))
  const summary = { id: planned.id, revision: 0, title: planned.title, bpm: planned.bpm, updated_at: '2026-11-03T12:00:00Z' }
  vi.mocked(prompts.listBeatPromptJobs).mockResolvedValue({ jobs: [{ id: 'e'.repeat(32), status: 'ready', created_at: '2026-11-03', updated_at: '2026-11-03T12:00:00Z', request: { prompt: 'Jazz', kit_id: 'test-kit', kit_manifest_sha256: beatKit().sha256 }, receipt_id: 'f'.repeat(32), document: planned, summary: 'Jazz groove' }] })
  vi.mocked(prompts.publishBeatPrompt).mockResolvedValue({ documents: [summary] })
  const node = await mount(), reads = vi.mocked(api.getBeat).mock.calls.length
  vi.mocked(api.listBeats).mockResolvedValue({ documents: [summary] })
  button(node, 'Save planned variations (local)').click(); await settle()
  expect(node.textContent).toContain('AI planned groove'); expect(api.getBeat).toHaveBeenCalledTimes(reads)
  expect(localStorage.getItem(`openfabric-beat-draft:${doc.id}`)).toContain('Keep this draft')
  button(node, 'Render these beats').click(); await settle()
  expect(api.renderBeat).toHaveBeenCalledWith(planned.id, expect.objectContaining({ expected_revision: 0 }), expect.any(AbortSignal))
  await advanced(node)
  expect(node.querySelector<HTMLInputElement>('input[maxlength="120"]')?.value).toBe('Keep this draft')
  expect(prompts.submitBeatPrompt).not.toHaveBeenCalled()
})

it('opens the persisted first prompt beat in Advanced instead of treating the review document as saved', async () => {
  const doc = beatDocument(), planned = { ...doc, id: '7'.repeat(32), title: 'Saved plan revision' }
  const summary = { id: planned.id, revision: 0, title: planned.title, bpm: planned.bpm, updated_at: '2026-11-03T12:00:00Z' }
  vi.mocked(prompts.listBeatPromptJobs).mockResolvedValue({ jobs: [{ id: 'e'.repeat(32), status: 'ready', created_at: '2026-11-03', updated_at: '2026-11-03T12:00:00Z', request: { prompt: 'Jazz', kit_id: 'test-kit', kit_manifest_sha256: beatKit().sha256 }, receipt_id: 'f'.repeat(32), document: { ...planned, title: 'Unpersisted review' }, created_documents: [summary] }] })
  const node = await mount()
  vi.mocked(api.getBeat).mockResolvedValue(planned)
  button(node, 'Edit first beat').click(); await settle()
  expect(api.getBeat).toHaveBeenLastCalledWith(planned.id, expect.any(AbortSignal))
  expect(node.querySelector<HTMLInputElement>('input[maxlength="120"]')?.value).toBe('Saved plan revision')
  expect(button(node, 'Advanced').getAttribute('aria-pressed')).toBe('true')
})

it('renders the latest saved revision after Advanced edits instead of the original prompt publication revision', async () => {
  const original = beatDocument(), summary = { id: original.id, revision: 0, title: original.title, bpm: original.bpm, updated_at: '2026-11-03T12:00:00Z' }
  vi.mocked(prompts.listBeatPromptJobs).mockResolvedValue({ jobs: [{ id: 'e'.repeat(32), status: 'ready', created_at: '2026-11-03', updated_at: '2026-11-03T12:00:00Z', request: { prompt: 'Jazz', kit_manifest_sha256: beatKit().sha256 }, receipt_id: 'f'.repeat(32), document: original, created_documents: [summary] }] })
  const node = await mount(); await advanced(node); step(node).click(); await settle()
  vi.mocked(api.listBeats).mockResolvedValue({ documents: [{ ...summary, revision: 1 }] })
  button(node, 'Save beat').click(); await settle(); button(node, 'Easy').click(); await settle()
  button(node, 'Render these beats').click(); await settle()
  expect(api.previewBeatStorage).toHaveBeenCalledWith(original.id, expect.objectContaining({ expected_revision: 1 }), expect.any(AbortSignal))
  expect(api.renderBeat).toHaveBeenCalledWith(original.id, expect.objectContaining({ expected_revision: 1 }), expect.any(AbortSignal))
})

it('refuses the complete render batch when a saved beat was removed instead of silently skipping it', async () => {
  const original = beatDocument(), summary = { id: original.id, revision: 0, title: original.title, bpm: original.bpm, updated_at: '2026-11-03T12:00:00Z' }
  vi.mocked(prompts.listBeatPromptJobs).mockResolvedValue({ jobs: [{ id: 'e'.repeat(32), status: 'ready', created_at: '2026-11-03', updated_at: '2026-11-03T12:00:00Z', request: { prompt: 'Jazz', kit_manifest_sha256: beatKit().sha256 }, receipt_id: 'f'.repeat(32), document: original, created_documents: [summary] }] })
  const node = await mount()
  vi.mocked(api.listBeats).mockResolvedValue({ documents: [] })
  button(node, 'Render these beats').click(); await settle()
  expect(api.previewBeatStorage).not.toHaveBeenCalled(); expect(api.renderBeat).not.toHaveBeenCalled()
  expect(node.textContent).toContain('This saved beat is unavailable.')
})

it('explains why a prompt beat with an unsaved Advanced draft cannot render', async () => {
  const original = beatDocument(), summary = { id: original.id, revision: 0, title: original.title, bpm: original.bpm, updated_at: '2026-11-03T12:00:00Z' }
  localStorage.setItem(`openfabric-beat-draft:${original.id}`, JSON.stringify({ ...original, title: 'Unsaved planned beat' }))
  vi.mocked(prompts.listBeatPromptJobs).mockResolvedValue({ jobs: [{ id: 'e'.repeat(32), status: 'ready', created_at: '2026-11-03', updated_at: '2026-11-03', request: { prompt: 'Jazz', kit_manifest_sha256: beatKit().sha256 }, receipt_id: 'f'.repeat(32), document: original, created_documents: [summary] }] })
  const node = await mount()
  button(node, 'Render these beats').click(); await settle()
  expect(api.renderBeat).not.toHaveBeenCalled()
  expect(node.textContent).toContain('Unsaved changes — save before rendering or switching beats.')
})

it('refreshes a prompt publication after an overlapping manual action finishes without discarding the draft', async () => {
  const doc = beatDocument(), summary = { id: '7'.repeat(32), revision: 0, title: 'Published while busy', bpm: 120, updated_at: '2026-11-03T12:00:00Z' }
  localStorage.setItem(`openfabric-beat-draft:${doc.id}`, JSON.stringify({ ...doc, title: 'Keep my draft' }))
  vi.mocked(prompts.listBeatPromptJobs).mockResolvedValue({ jobs: [{ id: 'e'.repeat(32), status: 'ready', created_at: '2026-11-03', updated_at: '2026-11-03T12:00:00Z', request: { prompt: 'Jazz', kit_manifest_sha256: beatKit().sha256 }, receipt_id: 'f'.repeat(32), document: doc }] })
  let publish: ((value: { documents: typeof summary[] }) => void) | undefined, manual: ((value: { documents: typeof summary[] }) => void) | undefined
  vi.mocked(prompts.publishBeatPrompt).mockImplementation(() => new Promise(resolve => { publish = resolve }))
  vi.mocked(api.createEasyBeats).mockImplementation(() => new Promise(resolve => { manual = resolve }))
  const node = await mount()
  button(node, 'Save planned variations (local)').click(); await settle()
  button(node, 'Create variations').click(); await settle()
  publish?.({ documents: [summary] }); await settle()
  vi.mocked(api.listBeats).mockResolvedValue({ documents: [summary] })
  manual?.({ documents: [{ ...summary, id: doc.id }] }); await settle()
  expect(api.listBeats).toHaveBeenCalledTimes(3)
  expect(node.textContent).toContain(summary.title)
  expect(localStorage.getItem(`openfabric-beat-draft:${doc.id}`)).toContain('Keep my draft')
})
