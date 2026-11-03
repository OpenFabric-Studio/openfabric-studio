<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { VideoMarker, VideoOverlay } from '../../api/contracts'

const props = defineProps<{
  aspect: 'landscape' | 'portrait' | 'square'
  overlays: VideoOverlay[]
  markers: VideoMarker[]
  playhead: number
  duration: number
  readOnly: boolean
}>()
const emit = defineEmits<{ place: [position: 'top' | 'center' | 'bottom'] }>()
const { t } = useI18n()
const slots = ['top', 'center', 'bottom'] as const
const active = computed(() => props.overlays.filter((item) => item.start_sec <= props.playhead && props.playhead <= item.end_sec))
const beats = computed(() => props.markers.filter((item) => item.kind === 'beat'))
function cues(position: typeof slots[number]) {
  return active.value.filter((item) => item.position === position)
}
</script>

<template>
  <section data-motion-layout class="space-y-3" :aria-label="t('videoWorkspace.motionLayoutTitle')">
    <h3 class="font-semibold">{{ t('videoWorkspace.motionLayoutTitle') }}</h3>
    <p data-motion-layout-note class="text-sm text-text-dim">{{ t('videoWorkspace.motionLayoutNote') }}</p>
    <div class="motion-frame" :data-motion-aspect="aspect">
      <div v-for="slot in slots" :key="slot" class="motion-slot" :data-motion-slot="slot">
        <span class="text-xs text-text-dim">{{ t(`videoWorkspace.${slot}`) }}</span>
        <p v-for="cue in cues(slot)" :key="cue.id" data-motion-cue>{{ cue.text }}</p>
        <p v-if="!cues(slot).length" class="text-xs text-text-dim">{{ t('videoWorkspace.motionEmptySlot') }}</p>
        <button type="button" :disabled="readOnly" @click="emit('place', slot)">{{ t('videoWorkspace.motionPlace') }}</button>
      </div>
      <div class="motion-beats" :aria-label="t('videoWorkspace.motionBeats')">
        <span v-for="beat in beats" :key="beat.id" data-motion-beat class="motion-beat" :style="{ left: `${duration > 0 ? Math.min(100, beat.time_sec / duration * 100) : 0}%` }"></span>
      </div>
    </div>
  </section>
</template>

<style scoped>
.motion-frame { position: relative; display: grid; grid-template-rows: 1fr 1fr 1fr auto; min-height: 220px; border: 1px dashed var(--border, #8a8478); border-radius: 12px; background: color-mix(in srgb, var(--panel-2, #f4f1ea) 80%, transparent); }
.motion-frame[data-motion-aspect='landscape'] { aspect-ratio: 16 / 9; }
.motion-frame[data-motion-aspect='portrait'] { aspect-ratio: 9 / 16; max-height: 420px; }
.motion-frame[data-motion-aspect='square'] { aspect-ratio: 1; max-height: 420px; }
.motion-slot { display: flex; flex-direction: column; justify-content: center; gap: 4px; padding: 8px 12px; }
.motion-beats { position: relative; height: 16px; border-top: 1px solid var(--border, #8a8478); }
.motion-beat { position: absolute; top: 2px; width: 2px; height: 12px; background: currentColor; }
</style>
