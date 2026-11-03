import { afterEach, expect, it, vi } from 'vitest'
import * as api from './beatPrompt'
import { beatDocument } from '../views/music/beatTestFixtures'

afterEach(() => vi.unstubAllGlobals())
const request = { prompt: 'Slow swung drums and bass', title: 'Idea', kit_id: 'test-kit', kit_manifest_sha256: 'b'.repeat(64), seed: 4471 }
const job = { id: 'a'.repeat(32), status: 'ready', created_at: '2026-11-03', updated_at: '2026-11-03T12:00:00Z', request, receipt_id: 'c'.repeat(32), document: beatDocument() }

it('validates requests before sending them and decodes saved prompt jobs', async () => {
  const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify(job)))
  vi.stubGlobal('fetch', fetcher)
  expect(() => api.quoteBeatPrompt({ ...request, prompt: ' ' })).toThrow()
  expect(fetcher).not.toHaveBeenCalled()
  expect(await api.getBeatPromptJob(job.id)).toMatchObject({ id: job.id, status: 'ready' })
  expect(fetcher).toHaveBeenCalledWith(`/api/beats/prompt/jobs/${job.id}`, expect.any(Object))
})

it('rejects mismatched job identities and invalid publication counts', async () => {
  const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify(job)))
  vi.stubGlobal('fetch', fetcher)
  await expect(api.getBeatPromptJob('d'.repeat(32))).rejects.toThrow('Mismatched beat plan')
  expect(() => api.publishBeatPrompt(job.id, { count: 11 })).toThrow()
  expect(() => api.getBeatPromptJob('../escape')).toThrow()
})

it('submits the approved request and verifies its returned identity', async () => {
  const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify({ ...job, request: { ...request, prompt: 'Other' } })))
  vi.stubGlobal('fetch', fetcher)
  await expect(api.submitBeatPrompt({ ...request, quote_id: 'c'.repeat(32), transfers_confirmed: true })).rejects.toThrow('Mismatched beat plan')
})

it('accepts backend request defaults when optional planning fields were omitted', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({ ...job, request: { ...request, title: 'Prompt beat', kit_id: 'procedural-core' } }))))
  await expect(api.submitBeatPrompt({ prompt: request.prompt, kit_manifest_sha256: request.kit_manifest_sha256, quote_id: 'c'.repeat(32), transfers_confirmed: true })).resolves.toMatchObject({ id: job.id })
})

it('rejects a quote for a different model and a publication with the wrong batch count', async () => {
  const fetcher = vi.fn().mockResolvedValueOnce(new Response(JSON.stringify({ id: 'c'.repeat(32), kind: 'music', model_id: 'other/model', model_fingerprint: 'a'.repeat(64), request_fingerprint: 'b'.repeat(64), estimated_usd: .1, expires_at: 9999999999, transfers: ['prompt'] }))).mockResolvedValueOnce(new Response(JSON.stringify({ documents: [{ id: job.id, revision: 0, title: 'Idea', bpm: 120, updated_at: '2026-11-03T12:00:00Z' }] })))
  vi.stubGlobal('fetch', fetcher)
  await expect(api.quoteBeatPrompt(request)).rejects.toThrow('Mismatched beat plan quote')
  await expect(api.publishBeatPrompt(job.id, { count: 2 })).rejects.toThrow('Mismatched planned variations')
})
