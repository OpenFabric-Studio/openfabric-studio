/** Typed API client for ACE Music V1 Flash generation. */
import { apiFetch } from './http'
import { parseAceMusicEngineStatus, parseAceMusicJob, parseAceMusicJobs, parseAceMusicRequest } from './generated'
import type { AceMusicEngineStatus, AceMusicJob, AceMusicJobs, AceMusicRequest } from './generated'

export type { AceMusicEngineStatus, AceMusicJob, AceMusicJobs, AceMusicRequest }

function jobPath(id: string): string {
  if (!/^[a-f0-9]{32}$/.test(id)) throw new TypeError('Invalid ACE Music job ID')
  return `/api/ace-music/jobs/${id}`
}

export function fetchEngineStatus(signal?: AbortSignal): Promise<AceMusicEngineStatus> {
  return apiFetch('/api/ace-music/engine', { signal }, parseAceMusicEngineStatus)
}

export function fetchJobs(signal?: AbortSignal): Promise<AceMusicJobs> {
  return apiFetch('/api/ace-music/jobs', { signal }, parseAceMusicJobs)
}

export function submitJob(request: AceMusicRequest, signal?: AbortSignal): Promise<AceMusicJob> {
  return apiFetch('/api/ace-music/jobs', { method: 'POST', signal, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(parseAceMusicRequest(request)) }, parseAceMusicJob)
}

export function fetchJob(identifier: string, signal?: AbortSignal): Promise<AceMusicJob> {
  return apiFetch(jobPath(identifier), { signal }, parseAceMusicJob)
}

export function cancelJob(identifier: string, signal?: AbortSignal): Promise<AceMusicJob> {
  return apiFetch(`${jobPath(identifier)}/cancel`, { method: 'POST', signal }, parseAceMusicJob)
}