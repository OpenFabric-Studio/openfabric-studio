<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { RouterLink, useRoute } from 'vue-router'
import { useOrchestratorStore } from '../../stores/orchestrator'
import { MODEL_LABELS, MODEL_ROUTES, useModelSwitch } from '../../composables/useModelSwitch'
import { ENGINE_STATUS_CLASSES, ENGINE_STATUS_KEYS, type DisplayEngineStatus } from '../../components/shared/enginePresentation'
import AppIcon from '../../components/shared/AppIcon.vue'
import type { ModelId } from '../../types'

const { t } = useI18n(), route = useRoute()
const orchestrator = useOrchestratorStore(), { selectModel } = useModelSwitch()
const models: ModelId[] = ['ace_step', 'yue2']
const selecting = ref<ModelId | null>(null), navigationFailed = ref(false)
const createOpen = ref(readFold('openfabric-music-create', true))
const toolsOpen = ref(readFold('openfabric-music-tools', true))
const menuOpen = ref(readFold('openfabric-music-menu', true))
function readFold(key: string, fallback: boolean): boolean {
  try {
    const stored = localStorage.getItem(key)
    return stored === null ? fallback : stored === 'open'
  } catch {
    return fallback
  }
}
function writeFold(key: string, open: boolean) {
  try { localStorage.setItem(key, open ? 'open' : 'closed') } catch { /* The menu stays as chosen for this visit. */ }
}
function toggleFold(which: 'create' | 'tools') {
  const target = which === 'create' ? createOpen : toolsOpen
  target.value = !target.value
  writeFold(which === 'create' ? 'openfabric-music-create' : 'openfabric-music-tools', target.value)
}
function toggleMenu() {
  menuOpen.value = !menuOpen.value
  writeFold('openfabric-music-menu', menuOpen.value)
}
const busy = computed(() => selecting.value !== null || orchestrator.switching || orchestrator.isBusy)
let alive = true, generation = 0
onBeforeUnmount(() => { alive = false; ++generation })
watch(() => route.name, name => {
  if (selecting.value !== null && name !== MODEL_ROUTES[selecting.value]) { ++generation; selecting.value = null }
})
function statusOf(id: ModelId): DisplayEngineStatus { return orchestrator.statuses[id]?.status ?? 'unknown' }
async function select(id: ModelId) {
  if (busy.value) return
  const request = ++generation
  selecting.value = id; navigationFailed.value = false
  try { await selectModel(id, () => alive && request === generation) }
  catch { if (alive && request === generation) navigationFailed.value = true }
  finally { if (alive && request === generation) selecting.value = null }
}
</script>

<template>
  <div class="music-apple" :class="{ 'menu-collapsed': !menuOpen }">
    <button v-if="!menuOpen" type="button" class="menu-toggle" :aria-expanded="false" @click="toggleMenu">{{ t('musicWorkspace.showMenu') }}</button>
    <nav v-show="menuOpen" class="music-menu" :aria-label="t('musicWorkspace.title')">
      <button type="button" class="menu-hide" :aria-expanded="true" @click="toggleMenu">{{ t('musicWorkspace.hideMenu') }}</button>
      <section class="menu-group">
        <button type="button" class="menu-heading" :aria-expanded="createOpen" @click="toggleFold('create')"><span class="disclosure" :class="{ open: createOpen }" aria-hidden="true" />{{ t('musicWorkspace.createSongs') }}</button>
        <div v-show="createOpen" role="group" :aria-label="t('musicWorkspace.model')">
          <button v-for="id in models" :key="id" type="button" :data-model="id" class="menu-row" :aria-pressed="route.name === MODEL_ROUTES[id]" :disabled="busy" @click="select(id)">
            <AppIcon :name="id" /><span class="menu-copy"><span class="menu-title">{{ MODEL_LABELS[id] }}</span><span class="menu-detail"><span class="status-dot" :class="ENGINE_STATUS_CLASSES[statusOf(id)]" aria-hidden="true" />{{ t(ENGINE_STATUS_KEYS[statusOf(id)]) }}</span></span><span class="chevron" aria-hidden="true" />
          </button>
          <RouterLink to="/music/stable-audio3" data-model="stable_audio3" class="menu-row" :aria-current="route.name === 'stable_audio3' ? 'page' : undefined"><AppIcon name="yue2" /><span class="menu-copy"><span class="menu-title">{{ t('localMusic.engines.stable_audio3') }}</span><span class="menu-detail">{{ t('localMusic.experimental') }}</span></span><span class="chevron" aria-hidden="true" /></RouterLink>
          <RouterLink to="/music/ace-music" data-model="ace_music" class="menu-row" :aria-current="route.name === 'ace-music' ? 'page' : undefined"><AppIcon name="yue2" /><span class="menu-copy"><span class="menu-title">{{ t('aceMusic.title') }}</span><span class="menu-detail">{{ t('localMusic.experimental') }}</span></span><span class="chevron" aria-hidden="true" /></RouterLink>
          <RouterLink to="/music/openrouter" data-model="openrouter" class="menu-row" :aria-current="route.name === 'openrouter-music' ? 'page' : undefined"><AppIcon name="yue2" /><span class="menu-copy"><span class="menu-title">{{ t('cloudMusic.title') }}</span><span class="menu-detail">OpenRouter</span></span><span class="chevron" aria-hidden="true" /></RouterLink>
        </div>
      </section>
      <section class="menu-group">
        <button type="button" class="menu-heading" :aria-expanded="toolsOpen" @click="toggleFold('tools')"><span class="disclosure" :class="{ open: toolsOpen }" aria-hidden="true" />{{ t('musicWorkspace.musicTools') }}</button>
        <div v-show="toolsOpen" role="group" :aria-label="t('musicWorkspace.musicTools')">
          <RouterLink to="/music/voice-replacement" class="menu-row" :aria-current="route.name === 'music-voice-replacement' ? 'page' : undefined"><span class="menu-glyph" aria-hidden="true">🎤</span><span class="menu-title">{{ t('replacement.title') }}</span><span class="chevron" aria-hidden="true" /></RouterLink>
          <RouterLink to="/music/beats" class="menu-row" :aria-current="route.name === 'music-beats' ? 'page' : undefined"><span class="menu-glyph" aria-hidden="true">🥁</span><span class="menu-title">{{ t('beats.title') }}</span><span class="chevron" aria-hidden="true" /></RouterLink>
          <RouterLink to="/music/beat-song-mix" class="menu-row" :aria-current="route.name === 'music-beat-song-mix' ? 'page' : undefined"><span class="menu-glyph" aria-hidden="true">🎚️</span><span class="menu-title">{{ t('beatSongMixes.title') }}</span><span class="chevron" aria-hidden="true" /></RouterLink>
          <RouterLink to="/music/mashups" class="menu-row" :aria-current="route.name === 'music-mashups' ? 'page' : undefined"><span class="menu-glyph" aria-hidden="true">🔀</span><span class="menu-title">{{ t('mashups.title') }}</span><span class="chevron" aria-hidden="true" /></RouterLink>
          <RouterLink to="/music/queue" class="menu-row" :aria-current="route.name === 'music-queue' ? 'page' : undefined"><span class="menu-glyph" aria-hidden="true">☰</span><span class="menu-title">{{ t('musicQueue.queue') }}</span><span class="chevron" aria-hidden="true" /></RouterLink>
          <RouterLink v-if="!route.path.startsWith('/music/lora')" to="/music/lora" class="menu-row"><span class="menu-glyph" aria-hidden="true">✦</span><span class="menu-title">{{ t('musicLora.manage') }}</span><span class="chevron" aria-hidden="true" /></RouterLink>
        </div>
      </section>
      <p v-if="busy" role="status" class="menu-note">{{ t('musicWorkspace.switching') }}</p>
      <p v-if="navigationFailed || orchestrator.switchError" role="alert" class="menu-note failed">{{ t('appNavigation.switchFailed') }}</p>
      <p id="music-switch-hint" class="menu-note">{{ t('musicWorkspace.switchHint') }}</p>
    </nav>
    <main class="apple-stage">
      <section v-if="route.name === 'music'" class="model-home">
        <h1>{{ t('musicWorkspace.createSongs') }}</h1>
        <p>{{ t('musicWorkspace.intro') }}</p>
        <div class="model-list">
          <button v-for="id in models" :key="id" type="button" class="model-card" :disabled="busy" @click="select(id)"><AppIcon :name="id" /><span><strong>{{ MODEL_LABELS[id] }}</strong><small>{{ t(ENGINE_STATUS_KEYS[statusOf(id)]) }}</small></span></button>
          <RouterLink to="/music/stable-audio3" class="model-card"><AppIcon name="yue2" /><span><strong>{{ t('localMusic.engines.stable_audio3') }}</strong><small>{{ t('localMusic.experimental') }}</small></span></RouterLink>
          <RouterLink to="/music/ace-music" class="model-card"><AppIcon name="yue2" /><span><strong>{{ t('aceMusic.title') }}</strong><small>{{ t('localMusic.experimental') }}</small></span></RouterLink>
          <RouterLink to="/music/openrouter" class="model-card"><AppIcon name="yue2" /><span><strong>{{ t('cloudMusic.title') }}</strong><small>OpenRouter</small></span></RouterLink>
        </div>
      </section>
      <router-view v-show="route.name !== 'music'" />
    </main>
  </div>
</template>

<style scoped>
.music-apple { display: grid; grid-template-columns: 300px minmax(0, 1fr); gap: 12px; align-items: start; }
.music-apple.menu-collapsed { grid-template-columns: auto minmax(0, 1fr); }
.menu-toggle, .menu-hide { position: sticky; top: 16px; min-height: 44px; padding: 0 14px; border: 1px solid var(--color-border); border-radius: 12px; background: var(--color-panel); color: var(--color-text); font-size: 14px; font-weight: 600; }
.menu-hide { position: static; width: 100%; margin-bottom: 8px; }
.music-menu { position: sticky; top: 16px; padding: 10px; border-radius: 18px; background: var(--color-panel); border: 1px solid var(--color-border); }
.menu-group + .menu-group { margin-top: 14px; }
.menu-heading { display: flex; width: 100%; align-items: center; gap: 8px; min-height: 32px; padding: 4px 8px; border: 0; background: transparent; color: var(--color-text-dim); font-size: 13px; font-weight: 650; letter-spacing: -0.01em; text-align: left; }
.disclosure { width: 0; height: 0; border-top: 4px solid transparent; border-bottom: 4px solid transparent; border-left: 6px solid currentColor; transition: transform 160ms ease; }
.disclosure.open { transform: rotate(90deg); }
.menu-row { display: flex; width: 100%; align-items: center; gap: 12px; min-height: 48px; margin-top: 2px; padding: 8px 10px; border: 0; border-radius: 12px; background: transparent; color: var(--color-text); text-align: left; text-decoration: none; }
.menu-row:hover { background: var(--color-panel-2); }
.menu-row[aria-pressed="true"], .menu-row[aria-current="page"] { background: color-mix(in srgb, var(--color-accent1) 22%, var(--color-panel)); color: var(--color-text); }
.menu-row:disabled { opacity: 0.55; }
.menu-copy { display: flex; min-width: 0; flex: 1; flex-direction: column; }
.menu-title { font-size: 15px; font-weight: 560; letter-spacing: -0.02em; }
.menu-detail, .menu-note { color: var(--color-text-dim); font-size: 12px; }
.menu-detail { display: flex; align-items: center; gap: 6px; }
.status-dot { width: 7px; height: 7px; border-radius: 99px; }
.menu-glyph { width: 28px; text-align: center; font-size: 16px; }
.chevron { width: 7px; height: 7px; margin-left: auto; border-top: 1.5px solid var(--color-text-dim); border-right: 1.5px solid var(--color-text-dim); transform: rotate(45deg); }
.menu-note { margin: 10px 8px 0; line-height: 1.4; }
.menu-note.failed { color: var(--color-status-failed); }
.apple-stage { min-width: 0; }
.model-home h1 { margin: 0; color: var(--color-text); font-size: 34px; font-weight: 700; letter-spacing: -0.03em; }
.model-home p { margin: 8px 0 18px; color: var(--color-text-dim); }
.model-list { display: grid; gap: 10px; }
.model-card { display: flex; align-items: center; gap: 14px; min-height: 72px; padding: 14px 16px; border: 1px solid var(--color-border); border-radius: 16px; background: var(--color-panel); color: var(--color-text); text-align: left; text-decoration: none; }
.model-card strong, .model-card small { display: block; }
.model-card strong { font-size: 17px; letter-spacing: -0.02em; }
.model-card small { color: var(--color-text-dim); }
.model-card:hover { background: var(--color-panel-2); }
.apple-stage :deep(.rounded-2xl) { border-color: var(--color-border); border-radius: 16px; background: var(--color-panel); }
@media (max-width: 860px) { .music-apple, .music-apple.menu-collapsed { grid-template-columns: minmax(0, 1fr); } .music-menu { position: static; } }
</style>
