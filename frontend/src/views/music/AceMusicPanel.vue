<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { RouterLink } from 'vue-router'
import * as aceMusic from '../../api/aceMusic'
import type { AceMusicEngineStatus, AceMusicJob } from '../../api/aceMusic'
import { ApiError } from '../../api/http'
import { createPollingLoop } from '../../composables/polling'
import MusicTermsCard from '../../components/shared/MusicTermsCard.vue'

const { t, te } = useI18n()
const engineStatus = ref<AceMusicEngineStatus | null>(null)
const jobs = ref<AceMusicJob[]>([])
const historyIncomplete = ref(false)
const busy = ref(false)
const error = ref('')
const termsBlocked = ref(false)

// Form fields. Blank seed means "no explicit seed" (null), never 0; an
// explicit 0 is a valid seed. Blank duration means model-led (null).
const title = ref('')
const prompt = ref('')
const lyrics = ref('')
const durationMode = ref<'auto' | 'manual'>('auto')
const duration = ref<number | ''>(60)
const seedMode = ref<'random' | 'manual'>('random')
const seed = ref<number | ''>(0)

const ready = computed(() =>
  engineStatus.value?.supported === true &&
  engineStatus.value.installed === true &&
  engineStatus.value.weights_ready === true
)

const readinessKey = computed(() =>
  !engineStatus.value?.supported ? 'unsupported'
    : !engineStatus.value.installed ? 'missingEngine'
    : !engineStatus.value.weights_ready ? 'missingWeights'
    : 'ready')

const active = computed(() =>
  jobs.value.some(job => job.status === 'queued' || job.status === 'running'))

const quarantined = computed(() => jobs.value.some(job => job.quarantined))

const durationValid = computed(() =>
  durationMode.value === 'auto' ||
  (duration.value !== '' && Number.isInteger(duration.value) && duration.value >= 10 && duration.value <= 600))

const seedValid = computed(() =>
  seedMode.value === 'random' ||
  (seed.value !== '' && Number.isInteger(seed.value) && seed.value >= 0 && seed.value <= 2147483647))

const canGenerate = computed(() =>
  !termsBlocked.value && ready.value && !active.value && !busy.value && !quarantined.value &&
  prompt.value.trim().length > 0 && prompt.value.length <= 4000 &&
  title.value.length <= 500 && lyrics.value.length <= 20000 &&
  durationValid.value && seedValid.value)

function ongoing(job: AceMusicJob): boolean {
  return job.status === 'queued' || job.status === 'running'
}

let alive = true
let generation = 0
let controller: AbortController | undefined

function errorText(code: string | null | undefined, fallback: string): string {
  if (code && te(`aceMusic.errors.${code}`)) return t(`aceMusic.errors.${code}`)
  switch (code) {
    case 'music_terms_required':
    case 'music_noncommercial_disabled':
    case 'ace_music_terms_unavailable':
      return t('aceMusic.termsBlocked')
    case 'insufficient_disk':
      return t('aceMusic.errors.insufficient_disk')
    default:
      return t(fallback)
  }
}

const poll = createPollingLoop(async context => {
  try {
    const response = await aceMusic.fetchJobs(context.signal)
    if (!context.isCurrent() || !alive) return false
    jobs.value = response.jobs
    historyIncomplete.value = response.history_incomplete ?? false
  } catch {
    // Polling errors are non-fatal; the next tick retries.
  }
  return active.value
}, 2500)

async function action(work: (signal: AbortSignal, isCurrent: () => boolean) => Promise<void>, failure = 'aceMusic.actionFailed') {
  if (!alive || busy.value) return
  poll.stop()
  const token = ++generation
  const request = new AbortController()
  const isCurrent = () => alive && token === generation && !request.signal.aborted
  controller = request
  busy.value = true
  error.value = ''
  try {
    await work(request.signal, isCurrent)
  } catch (cause) {
    if (isCurrent()) error.value = errorText(cause instanceof ApiError ? cause.message : null, failure)
  } finally {
    if (isCurrent()) {
      busy.value = false
      controller = undefined
      if (active.value) poll.start(false)
    }
  }
}

function load() {
  return action(async (signal, isCurrent) => {
    const [status, history] = await Promise.allSettled([
      aceMusic.fetchEngineStatus(signal),
      aceMusic.fetchJobs(signal),
    ])
    if (!isCurrent()) return
    if (status.status === 'fulfilled') engineStatus.value = status.value
    if (history.status === 'fulfilled') {
      jobs.value = history.value.jobs
      historyIncomplete.value = history.value.history_incomplete ?? false
    }
    if (status.status === 'rejected' || history.status === 'rejected') error.value = t('aceMusic.loadFailed')
  }, 'aceMusic.loadFailed')
}

function generate() {
  if (!canGenerate.value) return
  const request: aceMusic.AceMusicRequest = {
    engine: 'ace_music',
    title: title.value.trim(),
    prompt: prompt.value.trim(),
    lyrics: lyrics.value,
    duration_seconds: durationMode.value === 'manual' && duration.value !== '' ? duration.value : null,
    seed: seedMode.value === 'manual' && seed.value !== '' ? seed.value : null,
  }
  return action(async (signal, isCurrent) => {
    // A lost response is reconciled by the next poll; never auto-resubmit.
    const response = await aceMusic.submitJob(request, signal)
    if (isCurrent()) jobs.value = [response, ...jobs.value.filter(job => job.id !== response.id)]
  })
}

function cancel(job: AceMusicJob) {
  return action(async (signal, isCurrent) => {
    // A 200 on cancel is not proof of termination: the job stays visible and
    // polling continues until the backend reports a terminal state.
    const response = await aceMusic.cancelJob(job.id, signal)
    if (isCurrent()) jobs.value = jobs.value.map(existing => existing.id === response.id ? response : existing)
  })
}

function stageLabel(stage: AceMusicJob['stage']): string {
  const labels: Record<AceMusicJob['stage'], string> = {
    queued: t('aceMusic.stages.queued'),
    starting: t('aceMusic.stages.starting'),
    generating: t('aceMusic.stages.generating'),
    stopping: t('aceMusic.stages.stopping'),
    validating: t('aceMusic.stages.validating'),
    publishing: t('aceMusic.stages.publishing'),
    finished: t('aceMusic.stages.finished'),
  }
  return labels[stage]
}

function statusLabel(status: AceMusicJob['status']): string {
  const labels: Record<AceMusicJob['status'], string> = {
    queued: t('aceMusic.statuses.queued'),
    running: t('aceMusic.statuses.running'),
    done: t('aceMusic.statuses.done'),
    failed: t('aceMusic.statuses.failed'),
    cancelled: t('aceMusic.statuses.cancelled'),
    interrupted: t('aceMusic.statuses.interrupted'),
  }
  return labels[status]
}

function progressLabel(job: AceMusicJob): string {
  if (job.stage === 'finished') return t('aceMusic.stages.finished')
  // A null progress value is indeterminate; never fabricate a percentage.
  if (job.progress === null || job.progress === undefined) return t('aceMusic.progressIndeterminate')
  return `${stageLabel(job.stage)} · ${job.progress}%`
}

function durationLabel(job: AceMusicJob): string {
  if (job.actual_duration_seconds === null || job.actual_duration_seconds === undefined) return ''
  return t('aceMusic.actualDuration', { seconds: Math.round(job.actual_duration_seconds) })
}

onMounted(() => {
  void load()
  if (active.value) poll.start()
})

onBeforeUnmount(() => {
  alive = false
  ++generation
  controller?.abort()
  poll.stop()
})
</script>

<template>
  <div class="music-panel ace-music-panel">
    <h2 class="music-title">{{ t('aceMusic.title') }}</h2>
    <p v-if="readinessKey !== 'ready'" class="warning">
      {{ t(`aceMusic.${readinessKey}`) }}
      <RouterLink v-if="readinessKey !== 'unsupported'" to="/settings/modules" class="text-accent1 underline">
        {{ t('aceMusic.goToSettings') }}
      </RouterLink>
    </p>
    <p v-else class="text-xs text-text-dim">{{ t('aceMusic.ready') }}</p>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <p v-if="termsBlocked" class="warning" role="status">{{ t('aceMusic.termsBlocked') }}</p>
    <p v-if="quarantined" class="warning" role="status">{{ t('aceMusic.quarantinedHint') }}</p>

    <form class="music-form" @submit.prevent="generate">
      <label class="music-label">
        {{ t('aceMusic.titleLabel') }}
        <input v-model="title" name="title" type="text" maxlength="500" :disabled="busy" class="music-input" />
      </label>
      <label class="music-label">
        {{ t('aceMusic.promptLabel') }}
        <textarea v-model="prompt" name="prompt" required maxlength="4000" :disabled="busy" class="music-input" rows="3" />
      </label>
      <label class="music-label">
        {{ t('aceMusic.lyricsLabel') }}
        <textarea v-model="lyrics" name="lyrics" maxlength="20000" :disabled="busy" class="music-input" rows="4" />
      </label>
      <p class="text-xs text-text-dim">{{ t('aceMusic.lyricsHint') }}</p>
      <div class="field-row">
        <label class="music-label">
          {{ t('aceMusic.durationLabel') }}
          <select v-model="durationMode" name="durationMode" :disabled="busy" class="music-input">
            <option value="auto">{{ t('aceMusic.durationAuto') }}</option>
            <option value="manual">{{ t('aceMusic.durationManual') }}</option>
          </select>
        </label>
        <label v-if="durationMode === 'manual'" class="music-label">
          <input v-model.number="duration" name="duration" type="number" min="10" max="600" step="1" :disabled="busy" class="music-input" />
        </label>
      </div>
      <p class="text-xs text-text-dim">{{ t('aceMusic.durationHint') }}</p>
      <div class="field-row">
        <label class="music-label">
          {{ t('aceMusic.seedLabel') }}
          <select v-model="seedMode" name="seedMode" :disabled="busy" class="music-input">
            <option value="random">{{ t('aceMusic.seedRandom') }}</option>
            <option value="manual">{{ t('aceMusic.seedManual') }}</option>
          </select>
        </label>
        <label v-if="seedMode === 'manual'" class="music-label">
          <input v-model.number="seed" name="seed" type="number" min="0" max="2147483647" step="1" :disabled="busy" class="music-input" />
        </label>
      </div>
      <MusicTermsCard engine="ace_music" operation="generation" @blocked="termsBlocked = $event" />
      <button type="submit" class="music-button accent-gradient text-white" :disabled="!canGenerate">
        {{ busy ? t('aceMusic.generating') : t('aceMusic.generate') }}
      </button>
      <p v-if="active" class="text-xs text-text-dim">{{ t('aceMusic.generating') }}</p>
    </form>

    <section class="history">
      <h3>{{ t('aceMusic.history') }}</h3>
      <p v-if="historyIncomplete" class="warning">{{ t('aceMusic.historyIncomplete') }}</p>
      <ul class="job-list">
        <li v-for="job in jobs" :key="job.id" class="job-item" :class="job.status">
          <div class="job-info">
            <span class="job-title">{{ job.request.title || job.id.slice(0, 8) }}</span>
            <span class="job-status">{{ statusLabel(job.status) }}</span>
            <span v-if="ongoing(job)" class="job-stage">{{ progressLabel(job) }}</span>
            <span v-if="job.effective_seed !== null && job.effective_seed !== undefined" class="job-stage">
              {{ t('aceMusic.effectiveSeed', { seed: job.effective_seed }) }}
            </span>
            <span v-if="durationLabel(job)" class="job-stage">{{ durationLabel(job) }}</span>
            <span v-if="job.quarantined" class="job-error">{{ t('aceMusic.quarantined') }}</span>
            <span v-else-if="job.error_code" class="job-error">{{ errorText(job.error_code, 'aceMusic.actionFailed') }}</span>
          </div>
          <audio v-if="job.track" controls :src="job.track.audio_url" class="job-audio" />
          <button v-if="ongoing(job)" type="button" class="music-button" :disabled="busy" @click="cancel(job)">
            {{ job.stage === 'stopping' ? t('aceMusic.cancelling') : t('aceMusic.cancel') }}
          </button>
        </li>
      </ul>
    </section>

    <footer class="attribution">
      {{ t('aceMusic.attribution') }}
      <a href="https://github.com/ACE-Music/ACE-Music-V1-Flash" rel="noopener" target="_blank">ACE-Music-V1-Flash</a>
    </footer>
  </div>
</template>

<style scoped>
.ace-music-panel {
  max-width: 720px;
  margin: 0 auto;
  padding: 1.5rem;
}

.music-title {
  font-size: 1.5rem;
  font-weight: 700;
  margin-bottom: 1rem;
}

.music-form {
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
  margin-bottom: 2rem;
}

.music-label {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
  font-size: 0.875rem;
  font-weight: 500;
}

.music-input {
  padding: 0.5rem;
  border-radius: 6px;
  border: 1px solid var(--border, #444);
  background: var(--bg-input, #1a1a1a);
  color: inherit;
  font: inherit;
}

.field-row {
  display: flex;
  gap: 0.75rem;
  align-items: flex-end;
}

.music-button {
  padding: 0.5rem 1rem;
  border-radius: 6px;
  border: 1px solid var(--border, #444);
  background: var(--bg-button, #2a2a2a);
  color: inherit;
  cursor: pointer;
  font: inherit;
}

.music-button:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.error {
  padding: 0.5rem;
  border-radius: 6px;
  background: rgba(239, 68, 68, 0.1);
  color: #ef4444;
  font-size: 0.875rem;
  margin-bottom: 0.5rem;
}

.history {
  margin-top: 2rem;
}

.job-list {
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
  list-style: none;
  padding: 0;
}

.job-item {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
  padding: 0.75rem;
  border-radius: 8px;
  background: var(--bg-card, #222);
}

.job-item.done {
  border-left: 3px solid #22c55e;
}

.job-item.failed {
  border-left: 3px solid #ef4444;
}

.job-item.cancelled,
.job-item.interrupted {
  border-left: 3px solid #f59e0b;
}

.job-item:has(.job-error) {
  border-left-color: #f59e0b;
}

.job-info {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
}

.job-title {
  font-weight: 600;
}

.job-status {
  font-size: 0.75rem;
  opacity: 0.7;
}

.job-stage {
  font-size: 0.75rem;
  color: #6366f1;
}

.job-error {
  font-size: 0.75rem;
  color: #ef4444;
}

.job-audio {
  width: 100%;
}

.warning {
  padding: 0.5rem;
  border-radius: 6px;
  background: rgba(245, 158, 11, 0.1);
  font-size: 0.875rem;
  margin-bottom: 0.5rem;
}

.attribution {
  margin-top: 2rem;
  padding-top: 1rem;
  border-top: 1px solid var(--border, #333);
  font-size: 0.75rem;
  opacity: 0.7;
}

.attribution a {
  color: #6366f1;
}
</style>