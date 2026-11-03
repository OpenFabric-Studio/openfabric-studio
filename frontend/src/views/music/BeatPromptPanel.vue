<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { useI18n } from 'vue-i18n'
import * as api from '../../api/beatPrompt'
import * as provider from '../../api/openrouter'
import { ApiError, isDefiniteClientError } from '../../api/http'
import { parseBeatPromptRequest } from '../../api/generated'
import type { BeatDocumentSummary, BeatKitInfo, BeatPromptJob, BeatPromptRequest, OpenRouterCatalog, OpenRouterQuote, OpenRouterStatus } from '../../api/generated'

const props = defineProps<{ kits: BeatKitInfo[]; disabled?: boolean }>()
const emit = defineEmits<{ created: [items: BeatDocumentSummary[]]; render: [items: BeatDocumentSummary[]]; open: [id: string] }>()
const { t } = useI18n()
const prompt = ref(''), title = ref(''), kitId = ref(''), counts = ref<Record<string, number>>({})
const status = ref<OpenRouterStatus | null>(null), catalog = ref<OpenRouterCatalog | null>(null), jobs = ref<BeatPromptJob[]>([])
const quote = ref<OpenRouterQuote | null>(null), approved = ref(false), busy = ref(false), error = ref(''), historyIncomplete = ref(false), historyReady = ref(false), recoveryNeeded = ref(false)
const pendingPublications = ref<Record<string, number>>({}), publicationCounts = ref<Record<string, number>>({})
const now = ref(Date.now())
let alive = true, generation = 0, controller: AbortController | undefined, timer: ReturnType<typeof setTimeout> | undefined, clock: ReturnType<typeof setInterval> | undefined
const availableKits = computed(() => props.kits.filter(item => item.manifest.instruments.length > 0))
watch(availableKits, value => { if (!value.some(item => item.manifest.kit_id === kitId.value)) kitId.value = value.find(item => item.manifest.kit_id === 'procedural-core')?.manifest.kit_id ?? value[0]?.manifest.kit_id ?? '' }, { immediate: true })
const kit = computed(() => availableKits.value.find(item => item.manifest.kit_id === kitId.value))
const model = computed(() => catalog.value?.models?.find(item => item.id === 'openai/gpt-4.1-mini' && item.kind === 'beat_plan'))
const ready = computed(() => !!status.value?.enabled && !!status.value.credential_configured)
const catalogFresh = computed(() => !!catalog.value && catalog.value.expires_at * 1000 > now.value)
const request = computed<BeatPromptRequest | null>(() => {
  if (!kit.value) return null
  try { return parseBeatPromptRequest({ prompt: prompt.value.trim(), title: title.value.trim() || t('beats.prompt.defaultTitle'), kit_id: kit.value.manifest.kit_id, kit_manifest_sha256: kit.value.sha256, seed: 4471 }) } catch { return null }
})
const valid = computed(() => ready.value && catalogFresh.value && !!model.value && !!request.value && historyReady.value && !recoveryNeeded.value)
const locked = computed(() => busy.value || !!props.disabled)
function countValid(job: BeatPromptJob) { const value = counts.value[job.id]; return Number.isInteger(value) && value >= 1 && value <= 10 }
function invalidate() { quote.value = null; approved.value = false }
watch(request, invalidate, { flush: 'sync', deep: true })
function current(signal: AbortSignal) { return alive && !signal.aborted }
function pending(job: BeatPromptJob) { return job.status === 'queued' || job.status === 'planning' }
function money(value: number) { return `$${value.toFixed(6)}` }
function published(job: BeatPromptJob) { return job.created_documents ?? [] }
function failure(cause: unknown, fallback: string) {
  const keys: Readonly<Record<string, string>> = { catalog_stale: 'catalogStale', quote_stale: 'expired', provider_disabled: 'setupRequired', credential_required: 'setupRequired', model_unavailable: 'noModel', estimate_limit_exceeded: 'estimateLimit', beat_kit_invalid: 'kitUnavailable', beat_plan_kit_changed: 'kitUnavailable', beat_plan_kit_unsupported: 'kitUnsupported', beat_plan_already_published: 'publishConflict' }
  return t(`beats.prompt.${cause instanceof ApiError ? keys[cause.message] ?? fallback : fallback}`)
}
function schedule() {
  if (timer) clearTimeout(timer)
  if (alive && jobs.value.some(pending)) timer = setTimeout(() => { void history() }, 2500)
}
async function action(fn: (signal: AbortSignal) => Promise<void>, fallback: string) {
  if (!alive || busy.value) return
  if (timer) clearTimeout(timer)
  const token = ++generation, control = new AbortController(); controller = control; busy.value = true; error.value = ''
  try { await fn(control.signal) } catch (cause: unknown) { if (current(control.signal)) error.value = failure(cause, fallback) }
  finally { if (alive && token === generation) { busy.value = false; controller = undefined; schedule() } }
}
function applyHistory(value: Awaited<ReturnType<typeof api.listBeatPromptJobs>>) {
  jobs.value = value.jobs; historyIncomplete.value = value.history_incomplete ?? false
  historyReady.value = !historyIncomplete.value
  for (const job of value.jobs) counts.value[job.id] ??= 4
  if (!historyIncomplete.value) {
    recoveryNeeded.value = false
    for (const id of Object.keys(pendingPublications.value)) {
      const job = value.jobs.find(item => item.id === id)
      if (job && published(job).length) emit('created', published(job))
      delete pendingPublications.value[id]
    }
  }
}
function history() { return action(async signal => { const response = await api.listBeatPromptJobs(signal); if (current(signal)) applyHistory(response) }, 'historyFailed') }
function refresh() {
  if (locked.value) return
  invalidate()
  void action(async signal => { const response = await provider.refreshProviderCatalog(signal); if (current(signal)) catalog.value = response }, 'refreshFailed')
}
function review() {
  const body = request.value
  if (locked.value || !valid.value || !body) return
  const snapshot = JSON.stringify(body)
  invalidate()
  void action(async signal => {
    const response = await api.quoteBeatPrompt(body, signal)
    if (current(signal) && snapshot === JSON.stringify(request.value)) quote.value = response
  }, 'quoteFailed')
}
function plan() {
  const body = request.value, estimate = quote.value
  if (locked.value || !valid.value || !body || !estimate || !approved.value) return
  if (estimate.expires_at * 1000 <= Date.now()) { invalidate(); error.value = t('beats.prompt.expired'); return }
  invalidate()
  void action(async signal => {
    try {
      const job = await api.submitBeatPrompt({ ...body, quote_id: estimate.id, transfers_confirmed: true }, signal)
      if (!current(signal)) return
      jobs.value = [job, ...jobs.value.filter(item => item.id !== job.id)]
      counts.value[job.id] ??= 4
      recoveryNeeded.value = job.status === 'submission_unknown'
    } catch (cause: unknown) {
      if (current(signal) && !isDefiniteClientError(cause)) { recoveryNeeded.value = true; error.value = t('beats.prompt.submissionUnknown'); return }
      throw cause
    }
  }, 'submitFailed')
}
function publish(job: BeatPromptJob) {
  if (locked.value || job.status !== 'ready' || !job.document || published(job).length || !countValid(job) || pendingPublications.value[job.id]) return
  const requested = publicationCounts.value[job.id] ?? counts.value[job.id]
  publicationCounts.value[job.id] = requested
  void action(async signal => {
    try {
      const response = await api.publishBeatPrompt(job.id, { count: requested }, signal)
      if (!current(signal)) return
      jobs.value = jobs.value.map(item => item.id === job.id ? { ...item, created_documents: response.documents } : item)
      emit('created', response.documents)
    } catch (cause: unknown) {
      if (current(signal) && !isDefiniteClientError(cause)) { pendingPublications.value[job.id] = requested; error.value = t('beats.prompt.publishUnknown'); return }
      throw cause
    }
  }, 'publishFailed')
}
function open(job: BeatPromptJob) { const first = published(job)[0]; if (!locked.value && first) emit('open', first.id) }
onMounted(() => {
  clock = setInterval(() => { now.value = Date.now(); if (quote.value && quote.value.expires_at * 1000 <= now.value) { invalidate(); error.value = t('beats.prompt.expired') } }, 1000)
  void action(async signal => {
    const [settings, models, history] = await Promise.allSettled([provider.getProviderStatus(signal), provider.getProviderCatalog(signal), api.listBeatPromptJobs(signal)])
    if (!current(signal)) return
    if (settings.status === 'fulfilled') status.value = settings.value
    if (models.status === 'fulfilled') catalog.value = models.value
    if (history.status === 'fulfilled') applyHistory(history.value)
    if (settings.status === 'rejected' || models.status === 'rejected' || history.status === 'rejected') error.value = t('beats.prompt.loadFailed')
  }, 'loadFailed')
})
onBeforeUnmount(() => { alive = false; generation++; controller?.abort(); if (timer) clearTimeout(timer); if (clock) clearInterval(clock) })
</script>

<template>
  <section class="space-y-4 rounded-xl border border-accent1/30 bg-panel p-4" :aria-busy="busy" :aria-label="t('beats.prompt.heading')">
    <div><h3 class="font-semibold text-text">{{ t('beats.prompt.heading') }}</h3><p class="mt-2 text-sm text-text-dim">{{ t('beats.prompt.intro') }}</p><p class="mt-2 text-xs text-text-dim">{{ t('beats.prompt.sounds') }}</p></div>
    <RouterLink v-if="!ready" to="/settings#providers" class="inline-flex min-h-11 items-center text-sm text-accent2 underline">{{ t('beats.prompt.setup') }}</RouterLink>
    <p v-if="busy" role="status" class="text-sm text-text-dim">{{ t('beats.prompt.working') }}</p>
    <p v-if="error" role="alert" class="text-sm text-status-failed">{{ error }}</p>
    <p v-if="recoveryNeeded" role="alert" class="text-sm text-status-queued">{{ t('beats.prompt.submissionUnknown') }}</p>
    <form class="space-y-4" @submit.prevent="review">
      <label class="prompt-label">{{ t('beats.prompt.description') }}<textarea v-model="prompt" name="beat-prompt" rows="3" maxlength="2000" class="prompt-input resize-y" :placeholder="t('beats.prompt.placeholder')" :disabled="locked" /></label>
      <div class="grid gap-3 sm:grid-cols-2">
        <label class="prompt-label">{{ t('beats.prompt.name') }}<input v-model="title" name="beat-prompt-title" maxlength="120" class="prompt-input" :placeholder="t('beats.prompt.defaultTitle')" :disabled="locked" /></label>
        <label v-if="availableKits.length > 1" class="prompt-label">{{ t('beats.kit') }}<select v-model="kitId" name="beat-prompt-kit" class="prompt-input" :disabled="locked"><option v-for="item in availableKits" :key="item.sha256" :value="item.manifest.kit_id">{{ item.manifest.kit_id }}</option></select></label>
      </div>
      <p v-if="kit" class="text-xs text-text-dim">{{ t('beats.prompt.selectedKit', { kit: kit.manifest.kit_id }) }}</p>
      <p v-else class="text-sm text-status-queued">{{ t('beats.prompt.kitUnavailable') }}</p>
      <div class="flex flex-wrap items-center gap-3"><span class="text-sm text-text-dim">{{ model?.name || 'GPT-4.1 Mini' }} · OpenRouter</span><button type="button" class="prompt-button" :disabled="locked || !ready" @click="refresh">{{ t('beats.prompt.refresh') }}</button></div>
      <p v-if="ready && (!catalogFresh || !model)" class="text-sm text-text-dim">{{ t('beats.prompt.catalogStale') }}</p>
      <button type="submit" class="prompt-button" :disabled="locked || !valid">{{ t('beats.prompt.review') }}</button>
      <div v-if="quote" class="space-y-3 rounded-lg border border-accent1/30 bg-accent1/5 p-4">
        <p class="font-medium text-text">{{ t('beats.prompt.estimate', { cost: money(quote.estimated_usd) }) }} · {{ model?.name }} · OpenRouter</p>
        <p class="text-xs text-text-dim">{{ t('beats.prompt.estimateHint') }}</p>
        <p class="text-sm text-text-dim">{{ t('beats.prompt.transfer') }}</p>
        <details class="rounded-lg border border-border p-3"><summary class="min-h-11 cursor-pointer py-2 text-sm">{{ t('beats.prompt.transferReview') }}</summary><pre class="whitespace-pre-wrap break-words text-xs text-text-dim">{{ quote.prompt_preview || request?.prompt }}</pre><p class="mt-2 break-all text-xs text-text-dim">{{ request?.kit_id }} · {{ request?.kit_manifest_sha256 }}</p></details>
        <label class="flex min-h-11 items-start gap-3 text-sm text-text"><input v-model="approved" type="checkbox" class="mt-1" :disabled="locked" />{{ t('beats.prompt.approve') }}</label>
      </div>
      <button type="button" class="prompt-button border-accent2 bg-accent1/20" :disabled="locked || !valid || !quote || !approved" @click="plan">{{ t('beats.prompt.plan') }}</button>
    </form>
    <div class="space-y-3 border-t border-border pt-4">
      <div class="flex flex-wrap items-center justify-between gap-3"><h4 class="font-semibold">{{ t('beats.prompt.history') }}</h4><button type="button" class="prompt-button" :disabled="locked" @click="history">{{ t('beats.prompt.refreshHistory') }}</button></div>
      <p v-if="historyIncomplete" role="alert" class="text-sm text-status-queued">{{ t('beats.prompt.historyIncomplete') }}</p>
      <p v-if="!jobs.length" class="text-sm text-text-dim">{{ t('beats.prompt.empty') }}</p>
      <details v-for="(job, index) in jobs" :key="job.id" :open="index === 0" class="rounded-lg border border-border p-3">
        <summary class="min-h-11 cursor-pointer py-2 text-sm font-medium">{{ job.request.title || t('beats.prompt.defaultTitle') }} · {{ t(`beats.prompt.states.${job.status}`) }}</summary>
        <div class="space-y-3 pt-2">
          <p v-if="pending(job)" role="status" class="text-sm text-text-dim">{{ t('beats.prompt.ongoing') }}</p>
          <p v-if="job.status === 'submission_unknown'" role="alert" class="text-sm text-status-queued">{{ t('beats.prompt.submissionUnknown') }}</p>
          <p v-if="job.status === 'failed' || job.status === 'interrupted'" role="alert" class="text-sm text-status-failed">{{ t('beats.prompt.failed') }}</p>
          <p v-if="job.receipt" class="text-xs text-text-dim">{{ t('beats.prompt.receiptEstimate', { cost: money(job.receipt.estimated_usd) }) }}</p>
          <p v-if="job.receipt?.actual_cost_usd != null" class="text-xs text-text-dim">{{ t('beats.prompt.receiptActual', { cost: money(job.receipt.actual_cost_usd) }) }}</p>
          <template v-if="job.status === 'ready' && job.document">
            <p class="text-sm text-text">{{ job.summary }}</p>
            <p class="text-sm text-text-dim">{{ job.document.bpm }} BPM · {{ job.document.patterns[0]?.meter.numerator }}/{{ job.document.patterns[0]?.meter.denominator }} · {{ t('beats.prompt.swing', { percent: Math.round((job.document.global_swing ?? .5) * 100) }) }}</p>
            <p class="text-sm text-text-dim">{{ job.document.chain.map(item => `${item.section_label || item.pattern_id} (${item.pattern_id} × ${item.repeats ?? 1})`).join(' → ') }}</p>
            <p v-for="warning in job.warnings" :key="warning" class="text-sm text-status-queued">{{ warning }}</p>
            <details class="rounded-lg border border-border p-3"><summary class="min-h-11 cursor-pointer py-2 text-sm">{{ t('beats.prompt.parts') }}</summary><div v-for="pattern in job.document.patterns" :key="pattern.id" class="mt-3"><h5 class="text-sm font-medium">{{ t('beats.pattern', { pattern: pattern.id }) }} · {{ pattern.meter.numerator }}/{{ pattern.meter.denominator }} · {{ t('beats.prompt.bars', { count: pattern.bars ?? 1 }) }}</h5><ul class="mt-2 space-y-1 text-xs text-text-dim"><li v-for="lane in pattern.lanes" :key="lane.lane_id">{{ lane.label }} · {{ lane.instrument_id }} · {{ t('beats.prompt.notes', { count: lane.steps?.length ?? 0 }) }}</li></ul></div></details>
            <template v-if="!published(job).length">
              <p class="text-xs text-text-dim">{{ t('beats.prompt.variationsHint') }}</p>
              <label class="prompt-label sm:max-w-xs">{{ t('beats.easy.count') }}<input v-model.number="counts[job.id]" name="beat-prompt-count" type="number" min="1" max="10" step="1" class="prompt-input" :disabled="locked || !!publicationCounts[job.id]" /></label>
              <button type="button" class="prompt-button" :disabled="locked || !countValid(job) || !!pendingPublications[job.id]" @click="publish(job)">{{ t('beats.prompt.publish') }}</button>
            </template>
          </template>
          <div v-if="published(job).length" class="flex flex-wrap gap-3"><p class="w-full text-sm text-text-dim">{{ t('beats.prompt.saved', { count: published(job).length }) }}</p><button type="button" class="prompt-button" :disabled="locked" @click="emit('render', published(job))">{{ t('beats.easy.render') }}</button><button type="button" class="prompt-button" :disabled="locked" @click="open(job)">{{ t('beats.prompt.edit') }}</button></div>
        </div>
      </details>
    </div>
  </section>
</template>

<style scoped>
@reference "../../style.css";
.prompt-label { @apply flex flex-col gap-2 text-sm text-text-dim; }
.prompt-input { @apply min-h-11 w-full rounded-lg border border-border bg-panel-2 p-3 text-text focus-visible:outline-2 focus-visible:outline-accent1; }
.prompt-button { @apply min-h-11 rounded-lg border border-border px-4 py-2 text-sm font-medium text-text focus-visible:outline-2 focus-visible:outline-accent1 disabled:opacity-50; }
</style>
