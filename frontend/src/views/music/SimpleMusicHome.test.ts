// @vitest-environment happy-dom
import { afterEach, expect, it, vi } from 'vitest'
import { createApp, type App } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { i18n, setLocale } from '../../i18n'
import SimpleMusicHome from './SimpleMusicHome.vue'
import * as music from '../../api/musicQueue'

vi.mock('../../api/musicQueue', () => ({ musicQueueCatalog: vi.fn(), getMusicQueue: vi.fn(), previewMusicQueue: vi.fn(), enqueueMusicQueue: vi.fn(), controlMusicQueue: vi.fn() }))
vi.mock('../../components/shared/MusicTermsCard.vue', () => ({ default: { props: ['engine'], template: '<div />' } }))

let app: App | undefined
afterEach(() => { app?.unmount(); vi.useRealTimers() })

it('asks for a song in plain words and keeps advanced available', async () => {
  vi.useFakeTimers()
  setLocale('en')
  vi.mocked(music.musicQueueCatalog).mockResolvedValue({ engines: [{ engine: 'ace_step', supported: true, installed: true, weights_ready: true, managed_status: 'stopped', owned_instance: null, ready: true, error_code: '', setup_href: '/settings' }] })
  vi.mocked(music.getMusicQueue).mockResolvedValue({ revision: 1, status: 'idle', batches: [], active_item_id: null, error_code: '' })
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: SimpleMusicHome }, { path: '/music/:tool', component: { template: '<div />' } }] })
  app = createApp(SimpleMusicHome).use(i18n).use(router)
  const node = document.createElement('div')
  document.body.append(node)
  app.mount(node)
  await vi.dynamicImportSettled?.()
  await Promise.resolve()
  expect(node.textContent).toContain('What should it sound like?')
  expect(node.textContent).toContain('Make it')
  expect(node.textContent).toContain('Change the singer')
  expect(node.textContent).toContain('Advanced')
  expect(node.textContent).not.toContain('reviewed hashes')
})
