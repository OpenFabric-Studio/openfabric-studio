<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { RouterLink } from 'vue-router'
import * as aceMusic from '../../api/aceMusic'
import type { AceMusicEngineStatus, AceMusicJob } from '../../api/aceMusic'
import { ApiError } from '../../api/http'

const { t } = useI18n()
const engineStatus = ref<AceMusicEngineStatus | null>(null)
const jobs = ref<AceMusicJob[]>([])
const historyIncomplete = ref(false)
const busy = ref(false)
const error = ref('')

// Form fields
const title = ref('')
const prompt = ref('')
const lyrics = ref('')
const durationMode = ref<'auto' | 'manual'>('auto')
const duration = ref(60)
const seedMode = ref<'random' | 'manual'>('random')
const seed = ref(0)

const ready = computed(() =>
  engineStatus.value?.supported === true &&
  engineStatus.value.installed === true &&
  engineStatus.value.weights_ready === true
)

const active = computed(() =>
  jobs.value.some(job => job.status === 'queued' || job.status === 'running')
)

const canGenerate = computed(() =>
  ready.value && !active.value && !busy.value && prompt.value.trim().length > 0
)

function ongoing(job: AceMusicJob): boolean {
  return job.status === 'queued' || job.status === 'running'
}

let alive = true

onMounted(async () => {
  try {
    await refresh()
  } catch {
    error.value = t('aceMusic.loadFailed')
  }
  startPolling()
})

onBeforeUnmount(() => {
  alive = false
  if (pollTimer !== null) clearInterval(pollTimer)
})

async function refresh() {
  const [status, jobsResponse] = await Promise.all([
    aceMusic.fetchEngineStatus(),
    aceMusic.fetchJobs(),
  ])
  if (!alive) return
  engineStatus.value = status
  jobs.value = jobsResponse.jobs
  historyIncomplete.value = jobsResponse.history_incomplete ?? false
}

let pollTimer: ReturnType<typeof setInterval> | null = null

function startPolling() {
  pollTimer = setInterval(async () => {
    if (!alive) return
    try {
      await refresh()
    } catch {
      // Polling errors are non-fatal
    }
  }, 2500)
}

async function generate() {
  if (!canGenerate.value) return
  busy.value = true
  error.value = ''
  try {
    const request: aceMusic.AceMusicRequest = {
      engine: 'ace_music',
      title: title.value.trim(),
      prompt: prompt.value.trim(),
      lyrics: lyrics.value,
      duration_seconds: durationMode.value === 'manual' ? duration.value : null,
      seed: seedMode.value === 'manual' ? seed.value : null,
    }
    await aceMusic.submitJob(request)
    await refresh()
  } catch (err) {
    if (err instanceof ApiError) {
      error.value = err.message
    } else {
      error.value = t('aceMusic.actionFailed')
    }
  } finally {
    busy.value = false
  }
}

async function cancel(identifier: string) {
  try {
    await aceMusic.cancelJob(identifier)
    await refresh()
  } catch {
    error.value = t('aceMusic.actionFailed')
  }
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
</script>

<template>
  <div class="ace-music-panel">
    <h2>{{ t('aceMusic.title') }}</h2>

    <!-- Engine status -->
    <div v-if="engineStatus" class="engine-status" :class="{ ready, unsupported: !engineStatus.supported }">
      <p v-if="!engineStatus.supported">{{ t('aceMusic.unsupported') }}</p>
      <p v-else-if="!engineStatus.installed">{{ t('aceMusic.missingEngine') }}</p>
      <p v-else-if="!engineStatus.weights_ready">{{ t('aceMusic.missingWeights') }}</p>
      <p v-else>{{ t('aceMusic.ready') }}</p>
      <RouterLink v-if="!engineStatus.installed || !engineStatus.weights_ready" to="/settings">
        {{ t('aceMusic.goToSettings') }}
      </RouterLink>
    </div>

    <!-- Error display -->
    <div v-if="error" class="error-message">{{ error }}</div>

    <!-- Generation form -->
    <form v-if="ready" class="generation-form" @submit.prevent="generate">
      <div class="form-field">
        <label for="ace-music-title">{{ t('aceMusic.titleLabel') }}</label>
        <input id="ace-music-title" v-model="title" type="text" :placeholder="t('aceMusic.titlePlaceholder')" maxlength="500" />
      </div>

      <div class="form-field">
        <label for="ace-music-prompt">{{ t('aceMusic.promptLabel') }}</label>
        <textarea id="ace-music-prompt" v-model="prompt" rows="4" :placeholder="t('aceMusic.promptPlaceholder')" maxlength="4000" required />
      </div>

      <div class="form-field">
        <label for="ace-music-lyrics">{{ t('aceMusic.lyricsLabel') }}</label>
        <textarea id="ace-music-lyrics" v-model="lyrics" rows="6" :placeholder="t('aceMusic.lyricsPlaceholder')" maxlength="20000" />
        <small>{{ t('aceMusic.lyricsHint') }}</small>
      </div>

      <div class="form-field">
        <label>{{ t('aceMusic.durationLabel') }}</label>
        <div class="radio-group">
          <label>
            <input v-model="durationMode" type="radio" value="auto" />
            {{ t('aceMusic.durationAuto') }}
          </label>
          <label>
            <input v-model="durationMode" type="radio" value="manual" />
            {{ t('aceMusic.durationManual') }}
          </label>
        </div>
        <input v-if="durationMode === 'manual'" v-model.number="duration" type="number" min="10" max="600" step="1" />
        <small>{{ t('aceMusic.durationHint') }}</small>
      </div>

      <div class="form-field">
        <label>{{ t('aceMusic.seedLabel') }}</label>
        <div class="radio-group">
          <label>
            <input v-model="seedMode" type="radio" value="random" />
            {{ t('aceMusic.seedRandom') }}
          </label>
          <label>
            <input v-model="seedMode" type="radio" value="manual" />
            {{ t('aceMusic.seedManual') }}
          </label>
        </div>
        <input v-if="seedMode === 'manual'" v-model.number="seed" type="number" min="0" max="2147483647" step="1" />
      </div>

      <button type="submit" :disabled="!canGenerate || busy">
        {{ busy ? t('aceMusic.generating') : t('aceMusic.generate') }}
      </button>
    </form>

    <!-- Job history -->
    <div v-if="jobs.length > 0" class="job-history">
      <h3>{{ t('aceMusic.history') }}</h3>
      <div v-if="historyIncomplete" class="warning">{{ t('aceMusic.historyIncomplete') }}</div>
      <ul>
        <li v-for="job in jobs" :key="job.id" class="job-item" :class="job.status">
          <div class="job-info">
            <span class="job-title">{{ job.request.title || job.request.prompt.slice(0, 50) }}</span>
            <span class="job-status">{{ statusLabel(job.status) }}</span>
            <span v-if="ongoing(job)" class="job-stage">{{ stageLabel(job.stage) }}</span>
            <span v-if="job.status === 'done' && job.actual_duration_seconds" class="job-duration">
              {{ Math.round(job.actual_duration_seconds) }}s
            </span>
            <span v-if="job.error_code" class="job-error">{{ job.error_code }}</span>
          </div>
          <div v-if="ongoing(job)" class="job-actions">
            <button @click="cancel(job.id)">{{ t('aceMusic.cancel') }}</button>
          </div>
          <div v-if="job.track" class="job-track">
            <audio :src="job.track.audio_url" controls />
          </div>
        </li>
      </ul>
    </div>

    <!-- Attribution -->
    <div class="attribution">
      <p>
        {{ t('aceMusic.attribution') }}
        <a href="https://acemusic.ai" target="_blank" rel="noopener">ACE Music</a>
      </p>
    </div>
  </div>
</template>

<style scoped>
.ace-music-panel {
  padding: 1rem;
  max-width: 800px;
}

.engine-status {
  padding: 0.75rem;
  border-radius: 8px;
  margin-bottom: 1rem;
  background: var(--bg-secondary, #1a1a2e);
}

.engine-status.ready {
  border-left: 3px solid #22c55e;
}

.engine-status.unsupported {
  border-left: 3px solid #ef4444;
}

.error-message {
  padding: 0.75rem;
  border-radius: 8px;
  background: rgba(239, 68, 68, 0.1);
  border-left: 3px solid #ef4444;
  margin-bottom: 1rem;
}

.generation-form {
  display: flex;
  flex-direction: column;
  gap: 1rem;
}

.form-field {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
}

.form-field label {
  font-weight: 600;
  font-size: 0.875rem;
}

.form-field input,
.form-field textarea {
  padding: 0.5rem;
  border-radius: 6px;
  border: 1px solid var(--border, #333);
  background: var(--bg-input, #16213e);
  color: var(--text, #eee);
}

.form-field small {
  font-size: 0.75rem;
  opacity: 0.7;
}

.radio-group {
  display: flex;
  gap: 1rem;
}

.radio-group label {
  display: flex;
  align-items: center;
  gap: 0.25rem;
  font-weight: normal;
}

button[type="submit"] {
  padding: 0.75rem 1.5rem;
  border-radius: 8px;
  border: none;
  background: #4f46e5;
  color: white;
  font-weight: 600;
  cursor: pointer;
}

button[type="submit"]:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.job-history {
  margin-top: 2rem;
}

.job-history ul {
  list-style: none;
  padding: 0;
}

.job-item {
  padding: 0.75rem;
  border-radius: 8px;
  margin-bottom: 0.5rem;
  background: var(--bg-secondary, #1a1a2e);
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.job-item.done {
  border-left: 3px solid #22c55e;
}

.job-item.failed {
  border-left: 3px solid #ef4444;
}

.job-item.cancelled {
  border-left: 3px solid #f59e0b;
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