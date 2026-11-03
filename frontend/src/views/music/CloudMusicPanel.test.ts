// @vitest-environment happy-dom
import { beforeEach, afterEach, expect, it, vi } from 'vitest'
import { createApp, nextTick, type App } from 'vue'
import { createRouter, createMemoryHistory } from 'vue-router'
import { i18n, setLocale } from '../../i18n'
import * as provider from '../../api/openrouter'
import * as music from '../../api/cloudMusic'
import { ApiError } from '../../api/http'
import { parseCloudMusicJob } from '../../api/generated'
import type { OpenRouterCatalog, OpenRouterQuote } from '../../api/generated'
import CloudMusicPanel from './CloudMusicPanel.vue'
vi.mock('../../api/openrouter', () => ({ getProviderStatus: vi.fn(),getProviderCatalog: vi.fn(),refreshProviderCatalog: vi.fn() }))
vi.mock('../../api/cloudMusic',()=>({listCloudMusic:vi.fn(),quoteCloudMusic:vi.fn(),submitCloudMusic:vi.fn(),cancelCloudMusic:vi.fn()}))
let app: App | undefined
const catalog: OpenRouterCatalog={models:[{id:'google/lyria-3-clip-preview',name:'Lyria Clip',kind:'music',fingerprint:'a'.repeat(64),prices:[{unit:'request',rate_usd:.04,source:'published_model_page',resolution:null,generate_audio:null}],supported_durations:[],supported_resolutions:[],supported_aspect_ratios:[],supported_sizes:[],supported_frame_images:[],supports_generate_audio:false,supports_seed:false,supports_voice_cloning:false,supported_voices:[],input_character_limit:4096,warnings:[]}],fingerprint:'b'.repeat(64),fetched_at:'2026-10-05',expires_at:99999999999}
const quote: OpenRouterQuote={id:'c'.repeat(32),kind:'music',model_id:catalog.models?.[0]?.id ?? '',model_fingerprint:'a'.repeat(64),request_fingerprint:'d'.repeat(64),estimated_usd:.04,expires_at:99999999999,ceiling_is_estimate:true,transfers:['prompt'],warnings:[]}
async function settle(){for(let n=0;n<10;n++)await nextTick()}
async function mount(){const el=document.body.appendChild(document.createElement('div'));const router=createRouter({history:createMemoryHistory(),routes:[{path:'/',component:CloudMusicPanel},{path:'/settings',component:{render:()=>null}}]});await router.push('/');app=createApp(CloudMusicPanel).use(i18n).use(router);app.mount(el);await settle();return el}
function button(el: HTMLElement,text: string){const b=[...el.querySelectorAll('button')].find(b=>b.textContent?.trim()===text);if(!b)throw new Error(`Missing ${text}`);return b}
async function prompt(el: HTMLElement,text: string){const input=el.querySelector('textarea');if(!input)throw new Error('Missing prompt');input.value=text;input.dispatchEvent(new Event('input',{bubbles:true}));await settle()}
function input(el: HTMLElement,name: string) {
  const element=el.querySelector(`[name="${name}"]`)
  if(!(element instanceof HTMLInputElement || element instanceof HTMLTextAreaElement))throw new Error(`Missing input ${name}`)
  return element
}
async function fill(el: HTMLElement,name: string,value: string) {const element=input(el,name);element.value=value;element.dispatchEvent(new Event('input',{bubbles:true}));await settle()}
async function approve(el: HTMLElement) {const check=el.querySelector('input[type=checkbox]');if(!(check instanceof HTMLInputElement))throw new Error('Missing approval');check.checked=true;check.dispatchEvent(new Event('change',{bubbles:true}));await settle()}
function samplingCatalog(): OpenRouterCatalog {return {...catalog,models:(catalog.models??[]).map(model=>({...model,supports_seed:true,supports_temperature:true,supports_top_p:true}))}}
beforeEach(()=>{vi.clearAllMocks();setLocale('en');vi.mocked(provider.getProviderStatus).mockResolvedValue({enabled:true,credential_configured:true,credential_source:'session',secure_storage_available:false,estimate_limit_usd:1});vi.mocked(provider.getProviderCatalog).mockResolvedValue(catalog);vi.mocked(music.listCloudMusic).mockResolvedValue({jobs:[]});vi.mocked(music.quoteCloudMusic).mockResolvedValue(quote)})
afterEach(()=>{app?.unmount();app=undefined;document.body.replaceChildren()})
it('loads cached capabilities and job history without automatic paid generation',async()=>{const el=await mount();expect(el.textContent).toContain('Experimental');expect(music.submitCloudMusic).not.toHaveBeenCalled();expect(provider.refreshProviderCatalog).not.toHaveBeenCalled()})
it('requires explicit quote and transfer approval and invalidates it on edits',async()=>{const el=await mount();await prompt(el,'Warm jazz');button(el,'Review estimate').click();await settle();expect(music.quoteCloudMusic).toHaveBeenCalledWith({model:'google/lyria-3-clip-preview',prompt:'Warm jazz',seed:null,brief:null,temperature:null,top_p:null},expect.any(AbortSignal));expect(el.textContent).toContain('$0.040');expect(button(el,'Generate cloud music').disabled).toBe(true);const check=el.querySelector('input[type=checkbox]');if(!(check instanceof HTMLInputElement))throw new Error('Missing approval');check.checked=true;check.dispatchEvent(new Event('change',{bubbles:true}));await settle();expect(button(el,'Generate cloud music').disabled).toBe(false);await prompt(el,'Changed prompt');expect(el.textContent).not.toContain('$0.040');expect(music.submitCloudMusic).not.toHaveBeenCalled()})
it('does not expose internal failure details',async()=>{vi.mocked(provider.getProviderStatus).mockRejectedValue(new Error('/private/key'));const el=await mount();expect(el.textContent).not.toContain('/private/key');expect(el.textContent).toContain('Could not load')})
it('explains an expired catalog without implying a paid submission',async()=>{
  vi.mocked(music.quoteCloudMusic).mockRejectedValue(new ApiError('catalog_stale',409))
  const el=await mount();await prompt(el,'Warm jazz');button(el,'Review estimate').click();await settle()
  expect(el.textContent).toContain('Refresh models (free), then review the estimate again.')
  expect(el.textContent).not.toContain('Refresh history before starting another paid request')
  expect(button(el,'Generate cloud music').disabled).toBe(true)
  expect(music.submitCloudMusic).not.toHaveBeenCalled()
})
it('keeps unknown quote failures private and says no music was submitted',async()=>{
  vi.mocked(music.quoteCloudMusic).mockRejectedValue(new ApiError('/private/key',503))
  const el=await mount();await prompt(el,'Warm jazz');button(el,'Review estimate').click();await settle()
  expect(el.textContent).toContain('Could not review the estimate. No music generation was submitted.')
  expect(el.textContent).not.toContain('/private/key')
  expect(music.submitCloudMusic).not.toHaveBeenCalled()
})
it.each([true,false])('explains a completed provider request with local save recovery %s',async(canRetry)=>{
  const job=parseCloudMusicJob({id:'e'.repeat(32),status:'failed',title:'Generated song',created_at:'2026-11-03',request:{model:quote.model_id,prompt:'Warm jazz'},receipt_id:quote.id,output_sha256:'f'.repeat(64),can_retry_save:canRetry,error_code:'music_save_failed',receipt:{id:quote.id,owner_id:'music:'+'e'.repeat(32),kind:'music',model_id:quote.model_id,model_fingerprint:quote.model_fingerprint,request_fingerprint:quote.request_fingerprint,quote_id:quote.id,estimated_usd:.08,actual_cost_usd:.08,state:'completed',created_at:'2026-11-03',updated_at:'2026-11-03'}})
  vi.mocked(music.listCloudMusic).mockResolvedValue({jobs:[job]})
  const el=await mount()
  expect(el.textContent).toContain('Reported charge: $0.080')
  expect(el.textContent).toContain(canRetry ? 'Retry saving the retained download' : 'no download was retained')
  expect(el.textContent).not.toContain('Generation did not complete.')
  expect(music.submitCloudMusic).not.toHaveBeenCalled()
})
it('starts sampling in Auto and keeps Advanced collapsed',async()=>{
  vi.mocked(provider.getProviderCatalog).mockResolvedValue(samplingCatalog())
  const el=await mount();await prompt(el,'Warm jazz')
  expect(input(el,'temperature').value).toBe('');expect(input(el,'top_p').value).toBe('');expect(input(el,'seed').value).toBe('')
  const advanced=input(el,'temperature').closest('details');expect(advanced?.open).toBe(false)
  button(el,'Review estimate').click();await settle()
  expect(music.quoteCloudMusic).toHaveBeenCalledWith(expect.objectContaining({temperature:null,top_p:null,seed:null,brief:null}),expect.any(AbortSignal))
  expect(music.submitCloudMusic).not.toHaveBeenCalled()
})
it('quotes and submits a structured brief with exact sampling overrides and preview',async()=>{
  vi.mocked(provider.getProviderCatalog).mockResolvedValue(samplingCatalog())
  vi.mocked(music.quoteCloudMusic).mockResolvedValue({...quote,prompt_preview:'Style: soulful jazz\nBPM: 88\nLyrics: My own words'})
  vi.mocked(music.submitCloudMusic).mockResolvedValue(parseCloudMusicJob({id:'e'.repeat(32),status:'queued',title:'Test',created_at:'2026-11-03',request:{model:quote.model_id,prompt:'Guided music'},receipt_id:quote.id}))
  const el=await mount();await fill(el,'style','soulful jazz');await fill(el,'bpm','88');await fill(el,'lyrics','My own words')
  await fill(el,'temperature','0');await fill(el,'top_p','0.8');await fill(el,'seed','42')
  expect(button(el,'Review estimate').disabled).toBe(false)
  button(el,'Review estimate').click();await settle()
  const expected={model:quote.model_id,prompt:'',temperature:0,top_p:0.8,seed:42,brief:expect.objectContaining({style:'soulful jazz',bpm:88,lyrics:'My own words'})}
  expect(music.quoteCloudMusic).toHaveBeenCalledWith(expect.objectContaining(expected),expect.any(AbortSignal))
  expect(el.querySelector('pre')?.textContent).toBe('Style: soulful jazz\nBPM: 88\nLyrics: My own words')
  await approve(el);button(el,'Generate cloud music').click();await settle()
  expect(music.submitCloudMusic).toHaveBeenCalledWith(expect.objectContaining({...expected,quote_id:quote.id,transfers_confirmed:true}),expect.any(AbortSignal))
})
it.each([['style','jazz'],['mood','hopeful'],['bpm','88'],['key','A minor'],['instruments','piano'],['vocals','female lead'],['language','Spanish'],['lyrics','New lyrics'],['structure','Intro, verse, chorus'],['desired_length','about 2 minutes'],['temperature','0'],['top_p','0.8'],['seed','42']])('invalidates approval after editing %s',async(name,value)=>{
  vi.mocked(provider.getProviderCatalog).mockResolvedValue(samplingCatalog())
  const el=await mount();await prompt(el,'Warm jazz');button(el,'Review estimate').click();await settle();await approve(el)
  expect(button(el,'Generate cloud music').disabled).toBe(false)
  await fill(el,name,value)
  expect(button(el,'Generate cloud music').disabled).toBe(true);expect(el.querySelector('input[type=checkbox]')).toBeNull()
  expect(music.submitCloudMusic).not.toHaveBeenCalled()
})
it('resets only sampling overrides to Auto and requires a new estimate',async()=>{
  vi.mocked(provider.getProviderCatalog).mockResolvedValue(samplingCatalog())
  const el=await mount();await fill(el,'style','soulful jazz');await fill(el,'temperature','0');await fill(el,'top_p','0.8');await fill(el,'seed','42')
  button(el,'Review estimate').click();await settle();await approve(el);button(el,'Reset to Auto').click();await settle()
  expect(input(el,'style').value).toBe('soulful jazz');expect(input(el,'temperature').value).toBe('');expect(input(el,'top_p').value).toBe('');expect(input(el,'seed').value).toBe('')
  expect(button(el,'Generate cloud music').disabled).toBe(true)
})
it.each([['bpm','19'],['bpm','88.5'],['temperature','2.1'],['top_p','1.1']])('blocks invalid %s before an estimate',async(name,value)=>{
  vi.mocked(provider.getProviderCatalog).mockResolvedValue(samplingCatalog())
  const el=await mount();await prompt(el,'Warm jazz');await fill(el,name,value)
  expect(button(el,'Review estimate').disabled).toBe(true);expect(music.quoteCloudMusic).not.toHaveBeenCalled()
})
it('keeps the brief but drops unsupported overrides after a model change',async()=>{
  const supported=samplingCatalog()
  const unsupported=catalog.models?.[0];if(!unsupported)throw new Error('Missing model fixture')
  vi.mocked(provider.getProviderCatalog).mockResolvedValue({...supported,models:[...(supported.models??[]),{...unsupported,id:'google/lyria-3-pro-preview',name:'Other model'}]})
  const el=await mount();await fill(el,'style','soulful jazz');await fill(el,'temperature','1.5');await fill(el,'seed','42')
  const select=el.querySelector('select');if(!(select instanceof HTMLSelectElement))throw new Error('Missing model')
  select.value='google/lyria-3-pro-preview';select.dispatchEvent(new Event('change',{bubbles:true}));await settle()
  button(el,'Review estimate').click();await settle()
  expect(music.quoteCloudMusic).toHaveBeenCalledWith(expect.objectContaining({temperature:null,top_p:null,seed:null,brief:expect.objectContaining({style:'soulful jazz'})}),expect.any(AbortSignal))
})
it('preserves direction while a refreshed catalog invalidates the old approval',async()=>{
  vi.mocked(provider.getProviderCatalog).mockResolvedValue(samplingCatalog());vi.mocked(provider.refreshProviderCatalog).mockResolvedValue(samplingCatalog())
  const el=await mount();await fill(el,'style','soulful jazz');await fill(el,'temperature','0.73')
  button(el,'Review estimate').click();await settle();await approve(el);button(el,'Refresh models (free)').click();await settle()
  expect(input(el,'style').value).toBe('soulful jazz');expect(input(el,'temperature').value).toBe('0.73')
  expect(button(el,'Generate cloud music').disabled).toBe(true);expect(music.submitCloudMusic).not.toHaveBeenCalled()
})
