import { apiFetch } from './http'
import { parseBeatEasyResponse, parseBeatPromptJob, parseBeatPromptJobs, parseBeatPromptPublishRequest, parseBeatPromptRequest, parseBeatPromptSubmitRequest, parseOpenRouterQuote } from './generated'
import type { BeatPromptPublishRequest, BeatPromptRequest, BeatPromptSubmitRequest } from './generated'

const base = '/api/beats/prompt'
function path(id: string) { if (!/^[a-f0-9]{32}$/.test(id)) throw new TypeError('Invalid beat plan identifier'); return `${base}/jobs/${id}` }
function json(body: object, signal?: AbortSignal): RequestInit { return { method: 'POST', signal, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } }
export const quoteBeatPrompt = (body: BeatPromptRequest, signal?: AbortSignal) => apiFetch(`${base}/quote`, json(parseBeatPromptRequest(body), signal), value => {
  const quote = parseOpenRouterQuote(value)
  if (quote.kind !== 'beat_plan' || quote.model_id !== 'openai/gpt-4.1-mini') throw new TypeError('Mismatched beat plan quote')
  return quote
})
export function submitBeatPrompt(body: BeatPromptSubmitRequest, signal?: AbortSignal) {
  const request = parseBeatPromptSubmitRequest(body)
  return apiFetch(`${base}/jobs`, json(request, signal), value => {
    const job = parseBeatPromptJob(value)
    if (job.request.prompt !== request.prompt || request.title !== undefined && job.request.title !== request.title || request.kit_id !== undefined && job.request.kit_id !== request.kit_id || job.request.kit_manifest_sha256 !== request.kit_manifest_sha256 || request.seed !== undefined && job.request.seed !== request.seed) throw new TypeError('Mismatched beat plan')
    return job
  })
}
export const listBeatPromptJobs = (signal?: AbortSignal) => apiFetch(`${base}/jobs`, { signal }, parseBeatPromptJobs)
export const getBeatPromptJob = (id: string, signal?: AbortSignal) => apiFetch(path(id), { signal }, value => {
  const job = parseBeatPromptJob(value)
  if (job.id !== id) throw new TypeError('Mismatched beat plan')
  return job
})
export function publishBeatPrompt(id: string, body: BeatPromptPublishRequest, signal?: AbortSignal) {
  const request = parseBeatPromptPublishRequest(body)
  return apiFetch(`${path(id)}/publish`, json(request, signal), value => {
    const result = parseBeatEasyResponse(value)
    if (request.count !== undefined && result.documents.length !== request.count) throw new TypeError('Mismatched planned variations')
    return result
  })
}
