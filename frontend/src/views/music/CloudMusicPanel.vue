<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { RouterLink } from 'vue-router'
import * as provider from '../../api/openrouter'
import * as music from '../../api/cloudMusic'
import { ApiError } from '../../api/http'
import { parseOpenRouterMusicRequest } from '../../api/generated'
import type { CloudMusicJob, OpenRouterModel, OpenRouterMusicBrief, OpenRouterMusicRequest, OpenRouterQuote, OpenRouterStatus } from '../../api/generated'
const { t } = useI18n()
const warningKeys: Readonly<Record<string,string>> = { experimental_music: 'cloudProviders.warnings.experimental_music', fixed_song_estimate_from_published_page: 'cloudProviders.warnings.fixed_song_estimate_from_published_page' }
const errorKeys = new Map([['catalog_stale','cloudMusic.errors.catalogStale'],['estimate_limit_exceeded','cloudMusic.errors.estimateLimit'],['model_unavailable','cloudMusic.errors.modelUnavailable'],['provider_disabled','cloudMusic.errors.providerDisabled'],['credential_required','cloudMusic.errors.credentialRequired'],['quote_stale','cloudMusic.expired'],['input_too_large','cloudMusic.errors.inputTooLarge'],['music_parameters_unsupported','cloudMusic.errors.parametersUnsupported']])
function warningText(code: string) { return t(warningKeys[code] ?? 'cloudProviders.warnings.unknown') }
function failureText(job: CloudMusicJob) { return t(job.receipt?.state==='completed' ? job.can_retry_save ? 'cloudMusic.localSaveFailed' : 'cloudMusic.localAudioMissing' : 'cloudMusic.failed') }
const status=ref<OpenRouterStatus | null>(null)
const models=ref<OpenRouterModel[]>([])
const selected=ref(''), prompt=ref(''), title=ref(''), seed=ref<number | null>(null)
const temperature=ref<number | null>(null), topP=ref<number | null>(null)
const brief=ref<OpenRouterMusicBrief>({style:'',mood:'',bpm:null,key:'',instruments:'',vocals:'',language:'',lyrics:'',structure:'',desired_length:''})
const directionFields=[
  {key:'style',limit:300},{key:'mood',limit:200},{key:'key',limit:80},
  {key:'instruments',limit:500},{key:'vocals',limit:300},
  {key:'language',limit:80},{key:'desired_length',limit:80},
] as const
const historyIncomplete=ref(false)
const jobs=ref<CloudMusicJob[]>([]), quote=ref<OpenRouterQuote | null>(null), confirmed=ref(false), busy=ref(false), error=ref('')
const model=computed(()=>models.value.find(m=>m.id===selected.value))
const ready=computed(()=>!!status.value?.enabled && !!status.value?.credential_configured)
const hasBrief=computed(()=>Object.values(brief.value).some(value=>typeof value==='number'||typeof value==='string'&&value.trim().length>0))
const request=computed<OpenRouterMusicRequest | null>(()=>{
  try {
    return parseOpenRouterMusicRequest({model:selected.value,prompt:prompt.value.trim(),brief:hasBrief.value?brief.value:null,
      seed:model.value?.supports_seed?seed.value:null,
      temperature:model.value?.supports_temperature?temperature.value:null,
      top_p:model.value?.supports_top_p?topP.value:null})
  } catch {return null}
})
const valid=computed(()=>ready.value && !!model.value && !!request.value && (prompt.value.trim().length>0||hasBrief.value))
let alive=true, generation=0, controller: AbortController | undefined, timer: ReturnType<typeof setTimeout> | undefined
function current(signal: AbortSignal){return alive && !signal.aborted}
function numberInput(event: Event): number | null {
  const input=event.target
  return input instanceof HTMLInputElement && input.value!=='' && Number.isFinite(input.valueAsNumber)?input.valueAsNumber:null
}
function resetSampling(){temperature.value=null;topP.value=null;seed.value=null}
watch([selected,prompt,seed,temperature,topP,brief],()=>{quote.value=null;confirmed.value=false},{flush:'sync',deep:true})
async function action(fn: (signal: AbortSignal)=>Promise<void>, message='cloudMusic.actionFailed'){
  if(!alive || busy.value)return
  const token=++generation, request=new AbortController();controller=request;busy.value=true;error.value=''
  try{await fn(request.signal)}catch(cause){if(alive && token===generation)error.value=t(cause instanceof ApiError ? errorKeys.get(cause.message) ?? message : message)}finally{if(alive && token===generation){busy.value=false;controller=undefined;schedule()}}
}
function applyModels(value: OpenRouterModel[]){models.value=value.filter(m=>m.kind==='music');if(!models.value.some(m=>m.id===selected.value))selected.value=models.value[0]?.id ?? ''}
function schedule(){if(timer)clearTimeout(timer);if(!alive || !jobs.value.some(j=>j.status==='queued'||j.status==='running'))return;timer=setTimeout(()=>{void history()},2500)}
function history(){return action(async signal=>{const response=await music.listCloudMusic(signal);if(current(signal)){jobs.value=response.jobs;historyIncomplete.value=response.history_incomplete ?? false}},'cloudMusic.historyFailed')}
function refresh(){void action(async signal=>{const response=await provider.refreshProviderCatalog(signal);if(current(signal)){quote.value=null;confirmed.value=false;applyModels(response.models ?? [])}},'cloudMusic.refreshFailed')}
function review(){const body=request.value;if(!valid.value||!body)return;void action(async signal=>{const response=await music.quoteCloudMusic(body,signal);if(current(signal)){quote.value=response;confirmed.value=false}},'cloudMusic.quoteFailed')}
function generate(){const parameters=request.value;if(!valid.value || !parameters || !quote.value || !confirmed.value)return;if(quote.value.expires_at*1000<=Date.now()){quote.value=null;confirmed.value=false;error.value=t('cloudMusic.expired');return}const body={...parameters,title:title.value,quote_id:quote.value.id,transfers_confirmed:true};quote.value=null;confirmed.value=false;void action(async signal=>{const response=await music.submitCloudMusic(body,signal);if(current(signal))jobs.value=[response,...jobs.value.filter(j=>j.id!==response.id)]})}
function retrySave(job: CloudMusicJob){void action(async signal=>{const response=await music.retrySaveCloudMusic(job.id,signal);if(current(signal))jobs.value=jobs.value.map(j=>j.id===response.id ? response : j)})}
function cancel(job: CloudMusicJob){void action(async signal=>{const response=await music.cancelCloudMusic(job.id,signal);if(current(signal))jobs.value=jobs.value.map(j=>j.id===response.id ? response : j)})}
onMounted(()=>{void action(async signal=>{const value=await provider.getProviderStatus(signal);if(!current(signal))return;status.value=value;const response=await music.listCloudMusic(signal);if(!current(signal))return;jobs.value=response.jobs;historyIncomplete.value=response.history_incomplete ?? false;if(value.enabled && value.credential_configured){const catalog=await provider.getProviderCatalog(signal);if(current(signal))applyModels(catalog.models ?? [])}},'cloudMusic.loadFailed')})
onBeforeUnmount(()=>{alive=false;generation++;controller?.abort();if(timer)clearTimeout(timer)})
</script>
<template>
  <section class="space-y-5" :aria-busy="busy">
    <div class="rounded-xl border border-accent1/30 bg-accent1/5 p-5"><div class="flex items-center gap-3"><h2 class="text-lg font-semibold text-text">{{ t('cloudMusic.title') }}</h2><span class="rounded-full border border-accent1/30 px-2 py-1 text-xs text-accent2">{{ t('cloudMusic.experimental') }}</span></div><p class="mt-2 text-sm text-text-dim">{{ t('cloudMusic.intro') }}</p><p class="mt-2 text-xs leading-relaxed text-text-dim">{{ t('cloudMusic.limits') }}</p></div>
    <RouterLink v-if="!ready" to="/settings#providers" class="inline-flex min-h-11 items-center text-sm text-accent2 underline">{{ t('cloudMusic.setup') }}</RouterLink>
    <p v-if="historyIncomplete" role="alert" class="text-sm text-status-queued">{{ t('cloudProviders.historyIncomplete') }}</p>
    <p v-if="error" role="alert" class="text-sm text-status-failed">{{ error }}</p>
    <form class="space-y-4 rounded-xl border border-border bg-panel p-5" @submit.prevent="review">
      <div class="flex flex-wrap items-end gap-3"><label class="cloud-label flex-1">{{ t('cloudMusic.model') }}<select v-model="selected" class="cloud-input" :disabled="busy || !ready"><option v-for="item in models" :key="item.id" :value="item.id">{{ item.name }}</option></select></label><button class="cloud-button" type="button" :disabled="busy || !ready" @click="refresh">{{ t('cloudMusic.refresh') }}</button></div>
      <p v-if="!models.length" class="text-sm text-text-dim">{{ t('cloudMusic.noModels') }}</p>
      <label class="cloud-label">{{ t('cloudMusic.prompt') }}<textarea v-model="prompt" name="prompt" rows="4" maxlength="4000" class="cloud-input resize-y" :disabled="busy" :placeholder="t('cloudMusic.promptHint')" /></label>
      <label class="cloud-label">{{ t('cloudMusic.titleLabel') }}<input v-model="title" class="cloud-input" maxlength="500" :disabled="busy" /></label>
      <fieldset class="space-y-4 rounded-lg border border-border p-4" :disabled="busy" aria-describedby="cloud-music-direction-hint">
        <legend class="px-1 text-sm font-medium text-text">{{ t('cloudMusic.directionTitle') }}</legend>
        <p id="cloud-music-direction-hint" class="text-xs leading-relaxed text-text-dim">{{ t('cloudMusic.directionHelp') }}</p>
        <div class="grid gap-4 sm:grid-cols-2">
          <label v-for="field in directionFields" :key="field.key" class="cloud-label">
            {{ t(`cloudMusic.direction.${field.key}`) }}
            <input v-model="brief[field.key]" :name="field.key" :maxlength="field.limit" class="cloud-input" :placeholder="t(`cloudMusic.directionHints.${field.key}`)" />
          </label>
          <label class="cloud-label">{{ t('cloudMusic.bpm') }}
            <input :value="brief.bpm ?? ''" name="bpm" type="number" min="20" max="300" step="1" class="cloud-input" :placeholder="t('cloudMusic.auto')" @input="brief.bpm=numberInput($event)" />
          </label>
        </div>
        <label class="cloud-label">{{ t('cloudMusic.structure') }}
          <textarea v-model="brief.structure" name="structure" rows="2" maxlength="1000" class="cloud-input resize-y" :placeholder="t('cloudMusic.structureHint')" />
        </label>
        <label class="cloud-label">{{ t('cloudMusic.lyrics') }}
          <textarea v-model="brief.lyrics" name="lyrics" rows="5" maxlength="4000" class="cloud-input resize-y" :placeholder="t('cloudMusic.lyricsHint')" />
        </label>
        <p class="text-xs text-text-dim">{{ t('cloudMusic.briefLimit') }}</p>
      </fieldset>
      <details class="rounded-lg border border-border p-4">
        <summary class="cursor-pointer text-sm font-medium text-text focus-visible:outline-2 focus-visible:outline-accent1">{{ t('cloudMusic.advanced') }}</summary>
        <p id="cloud-music-sampling-hint" class="mt-3 text-xs leading-relaxed text-text-dim">{{ t('cloudMusic.samplingHelp') }}</p>
        <div class="mt-4 grid gap-4 sm:grid-cols-3" aria-describedby="cloud-music-sampling-hint">
          <label v-if="model?.supports_temperature" class="cloud-label">{{ t('cloudMusic.temperature') }}
            <input :value="temperature ?? ''" name="temperature" type="number" min="0" max="2" step="any" class="cloud-input" :disabled="busy" :placeholder="t('cloudMusic.auto')" @input="temperature=numberInput($event)" />
          </label>
          <label v-if="model?.supports_top_p" class="cloud-label">{{ t('cloudMusic.topP') }}
            <input :value="topP ?? ''" name="top_p" type="number" min="0" max="1" step="any" class="cloud-input" :disabled="busy" :placeholder="t('cloudMusic.auto')" @input="topP=numberInput($event)" />
          </label>
          <label v-if="model?.supports_seed" class="cloud-label">{{ t('cloudMusic.seed') }}
            <input :value="seed ?? ''" name="seed" type="number" min="0" max="2147483647" step="1" class="cloud-input" :disabled="busy" :placeholder="t('cloudMusic.auto')" @input="seed=numberInput($event)" />
          </label>
        </div>
        <p class="mt-3 text-xs text-text-dim">{{ t('cloudMusic.samplingCapabilities') }}</p>
        <button type="button" class="cloud-button mt-3" :disabled="busy || temperature===null&&topP===null&&seed===null" @click="resetSampling">{{ t('cloudMusic.resetSampling') }}</button>
      </details>
      <button type="submit" class="cloud-button" :disabled="busy || !valid">{{ t('cloudProviders.quote') }}</button>
      <div v-if="quote" class="space-y-3 rounded-lg border border-accent1/30 bg-accent1/5 p-4">
        <p class="font-medium text-text">{{ t('cloudMusic.estimate',{cost:quote.estimated_usd.toFixed(3)}) }}</p>
        <p class="text-xs text-text-dim">{{ t('cloudMusic.estimateHint') }}</p>
        <p v-for="warning in quote.warnings" :key="warning" class="text-xs text-text-dim">{{ warningText(warning) }}</p>
        <details v-if="quote.prompt_preview" class="rounded-lg border border-border p-3">
          <summary class="cursor-pointer text-sm text-text focus-visible:outline-2 focus-visible:outline-accent1">{{ t('cloudMusic.promptPreview') }}</summary>
          <pre class="mt-3 whitespace-pre-wrap break-words text-sm text-text-dim">{{ quote.prompt_preview }}</pre>
        </details>
        <label class="flex items-start gap-3 text-sm text-text"><input v-model="confirmed" type="checkbox" :disabled="busy" class="mt-1" />{{ t('cloudProviders.transfer') }}</label>
      </div>
      <button type="button" class="cloud-button bg-accent1 text-white" :disabled="busy || !valid || !quote || !confirmed" @click="generate">{{ t('cloudMusic.generate') }}</button>
    </form>
    <div class="space-y-4"><div class="flex items-center justify-between"><h3 class="font-semibold text-text">{{ t('cloudMusic.history') }}</h3><button class="cloud-button" :disabled="busy" @click="history">{{ t('cloudMusic.refreshJobs') }}</button></div><p v-if="!jobs.length" class="text-sm text-text-dim">{{ t('cloudMusic.empty') }}</p><article v-for="job in jobs" :key="job.id" class="space-y-3 rounded-xl border border-border bg-panel p-5"><div class="flex flex-wrap justify-between gap-3"><div><h4 class="font-medium text-text">{{ job.track?.title || job.title || t('cloudMusic.title') }}</h4><p class="mt-1 text-xs text-text-dim">{{ job.request.model }} · {{ t(`cloudMusic.states.${job.status}`) }}</p></div><button v-if="job.status==='queued'||job.status==='running'" class="cloud-button" :disabled="busy" @click="cancel(job)">{{ t('cloudMusic.cancel') }}</button></div><p v-if="job.receipt?.actual_cost_usd != null" class="text-xs text-text-dim">{{ t('cloudMusic.reportedCharge',{cost:job.receipt.actual_cost_usd.toFixed(3)}) }}</p><button v-if="job.can_retry_save" class="cloud-button" :disabled="busy" @click="retrySave(job)">{{ t('cloudMusic.retrySave') }}</button><audio v-if="job.track" :src="job.track.audio_url" controls preload="none" class="w-full" /><p v-if="job.status==='submission_unknown'" role="alert" class="text-sm text-status-queued">{{ t('cloudProviders.unknown') }}</p><p v-if="job.status==='failed'" role="alert" class="text-sm text-status-failed">{{ failureText(job) }}</p><p v-if="job.status==='canceled_tracking'||job.status==='running'" class="text-xs text-text-dim">{{ t('cloudMusic.cancelHint') }}</p></article></div>
  </section>
</template>
<style scoped>
@reference "../../style.css";
.cloud-label { @apply flex flex-col gap-2 text-sm text-text-dim; }
.cloud-input { @apply min-h-11 w-full rounded-lg border border-border bg-panel-2 p-3 text-text focus-visible:outline-2 focus-visible:outline-accent1; }
.cloud-button { @apply min-h-11 rounded-lg border border-border px-4 py-2 text-sm font-medium text-text focus-visible:outline-2 focus-visible:outline-accent1 disabled:opacity-50; }
</style>
