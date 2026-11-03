// @vitest-environment happy-dom
import { afterEach, expect, it } from 'vitest'
import { createApp, h, nextTick, type App } from 'vue'
import { createI18n } from 'vue-i18n'
import en from '../../locales/en'
import { videoWorkspaceEn } from '../../locales/videoWorkspace'
import type { VideoMarker, VideoOverlay } from '../../api/contracts'
import VideoMotionLayout from './VideoMotionLayout.vue'

let app: App | undefined
afterEach(() => { app?.unmount(); app = undefined; document.body.replaceChildren() })

const cue: VideoOverlay = { id: 'c'.repeat(32), kind: 'lyric', text: 'Chorus line', start_sec: 1, end_sec: 3, position: 'center', font_size: 36, color: '#ffffff' }
const beat: VideoMarker = { id: 'd'.repeat(32), time_sec: 1.5, kind: 'beat', label: 'beat', confidence: 1 }
const manual: VideoMarker = { id: 'e'.repeat(32), time_sec: 2, kind: 'manual', label: 'mark', confidence: 1 }

async function mount(playhead = 2) {
  const placed: string[] = []
  const i18n = createI18n({ legacy: false, locale: 'en', messages: { en: { ...en, videoWorkspace: videoWorkspaceEn } } })
  app = createApp({ render: () => h(VideoMotionLayout, {
    aspect: 'portrait', overlays: [cue], markers: [beat, manual], playhead, duration: 8, readOnly: false,
    onPlace: (position: string) => { placed.push(position) },
  }) })
  app.use(i18n).mount(document.body.appendChild(document.createElement('div')))
  await nextTick()
  return { placed }
}

it('shows the active cue and beat ticks without claiming to be the rendered frame', async () => {
  await mount()
  expect(document.querySelector('[data-motion-layout-note]')?.textContent).toContain('not the rendered frame')
  expect(document.querySelector('[data-motion-slot=center]')?.textContent).toContain('Chorus line')
  expect(document.querySelector('[data-motion-slot=top]')?.textContent).not.toContain('Chorus line')
  expect(document.querySelectorAll('[data-motion-beat]')).toHaveLength(1)
  expect(document.querySelector('[data-motion-aspect]')?.getAttribute('data-motion-aspect')).toBe('portrait')
  expect(document.querySelector('canvas')).toBeNull()
  expect(document.querySelector('img')).toBeNull()
})

it('hides a cue that is outside the playhead and places text in the chosen slot', async () => {
  const { placed } = await mount(0)
  expect(document.querySelector('[data-motion-cue]')).toBeNull()
  const center = document.querySelector('[data-motion-slot=center] button')
  if (!(center instanceof HTMLButtonElement)) throw new Error('Missing place button')
  center.click()
  expect(placed).toEqual(['center'])
})
