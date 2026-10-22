<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { useI18n } from 'vue-i18n'
import * as music from '../../api/musicQueue'
import type { MusicQueueCatalog, MusicQueueEngineSelection, MusicQueueSnapshot } from '../../api/generated'
import MusicTermsCard from '../../components/shared/MusicTermsCard.vue'

const emit = defineEmits<{ advanced: [] }>()
const { t } = useI18n()
const description = ref(''), vocals = ref(false), length = ref<'short' | 'medium' | 'long'>('medium')
const catalog = ref<MusicQueueCatalog | null>(null), snapshot = ref<MusicQueueSnapshot | null>(null)
const blocked = ref(false), busy = ref(false), error = ref('')
let alive = true, timer: ReturnType<typeof setTimeout> | undefined
const seconds = { short: 30, medium: 60, long: 120 } as const
const engine = computed(() => {
  const ready = (name: MusicQueueEngineSelection['engine']) => catalog.value?.engines.some(row => row.engine === name && row.ready) === true
  if (vocals.value) return ready('ace_step') ? 'ace_step' : ready('yue2') ? 'yue2' : null
  return ready('ace_step') ? 'ace_step' : ready('stable_audio3') ? 'stable_audio3' : null
})
const running = computed(() => snapshot.value?.status === 'running' || snapshot.value?.status === 'pausing')
const latestTrack = computed(() => {
  const batches = snapshot.value?.batches ?? []
  for (let index = batches.length - 1; index >= 0; index -= 1) {
    const items = batches[index]?.items ?? []
    for (let itemIndex = items.length - 1; itemIndex >= 0; itemIndex -= 1) {
      const track = items[itemIndex]?.tracks?.at(-1)
      if (track) return track
    }
  }
  return null
})

async function refresh() {
  try {
    const [models, queue] = await Promise.all([music.musicQueueCatalog(), music.getMusicQueue()])
    if (!alive) return
    catalog.value = models
    snapshot.value = queue
  } catch { if (alive) error.value = t('musicQueue.errors.observe') }
  if (alive) timer = setTimeout(() => void refresh(), 2500)
}
async function make() {
  const chosen = engine.value, queue = snapshot.value
  if (!chosen || !queue || !description.value.trim() || busy.value || blocked.value) return
  busy.value = true
  error.value = ''
  try {
    const preview = await music.previewMusicQueue({ brief: { title: '', description: description.value.trim(), lyrics: '', instrumental: !vocals.value, duration_seconds: seconds[length.value], bpm: null, key: '', language: '' }, selections: [{ engine: chosen, variations: 1 }] })
    if (!preview.can_enqueue) { error.value = t('musicWorkspace.notReady'); return }
    const saved = await music.enqueueMusicQueue({ brief: preview.brief, selections: preview.selections, preview_fingerprint: preview.fingerprint, revision: queue.revision, submission_key: crypto.randomUUID() })
    snapshot.value = saved
    if (saved.status === 'idle') snapshot.value = await music.controlMusicQueue({ revision: saved.revision, action: 'start' })
  } catch { error.value = t('musicWorkspace.notReady') }
  finally { busy.value = false }
}
async function stop() {
  const queue = snapshot.value
  if (!queue || busy.value) return
  busy.value = true
  try { snapshot.value = await music.controlMusicQueue({ revision: queue.revision, action: 'cancel_active' }) }
  catch { error.value = t('musicWorkspace.notReady') }
  finally { busy.value = false }
}
onMounted(() => { void refresh() })
onBeforeUnmount(() => { alive = false; clearTimeout(timer) })
</script>

<template>
  <div class="space-y-6">
    <section class="space-y-4 rounded-2xl border border-border bg-panel p-5 sm:p-6">
      <label class="block space-y-2 text-sm text-text"><span class="font-medium">{{ t('musicWorkspace.simpleTitle') }}</span><textarea v-model="description" rows="3" class="w-full rounded-lg border border-border bg-bg px-3 py-2 text-text" :placeholder="t('musicWorkspace.simplePlaceholder')" /></label>
      <div class="flex flex-wrap gap-2" role="group" :aria-label="t('musicQueue.vocals')">
        <button type="button" class="min-h-11 rounded-lg border px-4 text-sm" :class="vocals ? 'border-accent2 bg-accent1/20 text-text' : 'border-border text-text-dim'" :aria-pressed="vocals" @click="vocals = true">{{ t('musicWorkspace.vocalsYes') }}</button>
        <button type="button" class="min-h-11 rounded-lg border px-4 text-sm" :class="!vocals ? 'border-accent2 bg-accent1/20 text-text' : 'border-border text-text-dim'" :aria-pressed="!vocals" @click="vocals = false">{{ t('musicWorkspace.vocalsNo') }}</button>
      </div>
      <div class="flex flex-wrap gap-2" role="group" :aria-label="t('musicWorkspace.length')">
        <button v-for="choice in (['short', 'medium', 'long'] as const)" :key="choice" type="button" class="min-h-11 rounded-lg border px-4 text-sm" :class="length === choice ? 'border-accent2 bg-accent1/20 text-text' : 'border-border text-text-dim'" :aria-pressed="length === choice" @click="length = choice">{{ t(`musicWorkspace.lengths.${choice}`) }}</button>
      </div>
      <MusicTermsCard v-if="engine" :engine="engine" operation="generation" @blocked="blocked = $event" />
      <p class="text-xs text-text-dim">{{ engine ? t('musicWorkspace.usingModel') : t('musicWorkspace.notReady') }}</p>
      <p v-if="error" role="alert" class="text-sm text-status-failed">{{ error }}</p>
      <p v-if="running" role="status" class="text-sm text-text">{{ t('musicWorkspace.making') }}</p>
      <div class="flex flex-wrap gap-2">
        <button type="button" class="min-h-11 rounded-lg border border-accent2 bg-accent1 px-4 text-sm text-white disabled:opacity-50" :disabled="busy || blocked || !engine || !description.trim()" @click="make">{{ t('musicWorkspace.makeIt') }}</button>
        <button v-if="running" type="button" class="min-h-11 rounded-lg border border-border px-4 text-sm" :disabled="busy" @click="stop">{{ t('musicWorkspace.stop') }}</button>
        <button type="button" class="min-h-11 rounded-lg border border-border px-4 text-sm text-accent2" @click="emit('advanced')">{{ t('musicWorkspace.advanced') }}</button>
      </div>
      <audio v-if="latestTrack" class="w-full" controls :src="`/api/tracks/${latestTrack.id}/audio`" />
    </section>
    <section class="space-y-3">
      <h2 class="text-lg font-semibold text-text">{{ t('musicWorkspace.changeSong') }}</h2>
      <div class="grid gap-3 sm:grid-cols-3">
        <RouterLink to="/music/voice-replacement" class="rounded-xl border border-border p-4 text-sm text-text focus-visible:outline-2 focus-visible:outline-accent2">{{ t('musicWorkspace.changeSinger') }}</RouterLink>
        <RouterLink to="/music/beat-song-mix" class="rounded-xl border border-border p-4 text-sm text-text focus-visible:outline-2 focus-visible:outline-accent2">{{ t('musicWorkspace.underSong') }}</RouterLink>
        <RouterLink to="/music/mashups" class="rounded-xl border border-border p-4 text-sm text-text focus-visible:outline-2 focus-visible:outline-accent2">{{ t('musicWorkspace.mixSongs') }}</RouterLink>
      </div>
    </section>
  </div>
</template>
