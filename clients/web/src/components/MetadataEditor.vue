<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, useId } from "vue";
import { useI18n } from "vue-i18n";
import { type MetadataItem, type MetadataJob, metadata } from "@/api/client";
import EpisodeAssociationForm from "@/components/EpisodeAssociationForm.vue";
import MetadataLockButton from "@/components/MetadataLockButton.vue";
import ModalDialog from "@/components/ModalDialog.vue";

const modalFormId = useId();
const props=defineProps<{itemId:number; association?:boolean}>();
const emit=defineEmits<{close:[];saved:[];associated:[itemId:number]}>();
const {t,te}=useI18n();
const value=ref<MetadataItem|null>(null);
const pending=ref(false);
const loading=ref(true);
const error=ref("");
const notice=ref("");
const reloadRequired=ref(false);
const draft=ref<Record<string,string>>({});
const locks=ref<string[]>([]);
const searchQuery=ref("");
const matches=ref<Awaited<ReturnType<typeof metadata.search>>>([]);
const searchLoading=ref(false);
const searched=ref(false);
const provider=ref<"tmdb"|"anidb">("tmdb");
const providerError=ref("");
const providerStatus=ref<Awaited<ReturnType<typeof metadata.providers>>|null>(null);
const lifetime=new AbortController();
let searchRequest:AbortController|undefined;
const textFields=["title","original_title","sort_title","tagline","overview","original_language","release_date","season_number","episode_number"] as const;
const structuredFields=["aliases","genres","keywords","credits","studios","countries","provider_ids"] as const;
const allFields=[...textFields,...structuredFields];
function isTextFieldVisible(field: string, item: MetadataItem): boolean {
  if (field === "season_number") return !item.can_associate_episode && ["season", "episode"].includes(item.kind);
  if (field === "episode_number") return !item.can_associate_episode && item.kind === "episode";
  return true;
}
const visibleTextFields = computed(() => {
  const item = value.value;
  return item ? textFields.filter(field => isTextFieldVisible(field, item)) : [];
});
const hiddenNumberingLocks = computed(() => {
  const item = value.value;
  return item?.locked_fields.filter(field => !isTextFieldVisible(field, item)) ?? [];
});
const canIdentify=computed(()=>value.value?.kind === "movie" || value.value?.kind === "series");
const hasProvider=computed(()=>providerStatus.value?.tmdb_configured || providerStatus.value?.anidb_configured);
function snapshot(item:MetadataItem){
  return Object.fromEntries(allFields.map(field=>[field,structuredFields.includes(field as typeof structuredFields[number]) ? JSON.stringify(item[field],null,2) : String(item[field] ?? "")]));
}
const baseline = computed(() => value.value ? snapshot(value.value) : {});
const editedFields = computed(() => new Set(allFields.filter(field => draft.value[field] !== baseline.value[field])));
function savedLocks(item: MetadataItem): string[] {
  return item.locked
    ? [...new Set([...item.locked_fields, ...allFields.filter(field => isTextFieldVisible(field, item)), "poster", "backdrop"])]
    : [...item.locked_fields];
}
const dirty = computed(() => !!value.value && (
  editedFields.value.size > 0 ||
  [...locks.value].sort().join() !== savedLocks(value.value).sort().join()
));
function toggleLock(field: string) {
  locks.value = locks.value.includes(field) ? locks.value.filter(lock => lock !== field) : [...locks.value, field];
}
function adopt(item: MetadataItem) {
  value.value = item;
  draft.value = snapshot(item);
  locks.value = savedLocks(item);
}
function errorMessage(cause:unknown){return cause && typeof cause==="object" && "status" in cause && cause.status===409 ? t("metadata.conflict") : cause instanceof Error ? cause.message : t("metadata.failed");}
async function load():Promise<boolean>{
  loading.value=true;error.value="";notice.value="";
  try{
    const result=await metadata.get(props.itemId,lifetime.signal);lifetime.signal.throwIfAborted();
    adopt(result);searchQuery.value=result.title;reloadRequired.value=false;return true;
  }catch(cause){
    if(!lifetime.signal.aborted){error.value=errorMessage(cause);reloadRequired.value=!!value.value;}
    return false;
  }finally{if(!lifetime.signal.aborted)loading.value=false;}
}
async function mutate(action:()=>Promise<MetadataItem|MetadataJob>,message="metadata.saved"){
  if(pending.value || reloadRequired.value) return;
  pending.value=true;error.value="";notice.value="";
  try{
    const result=await action();if(lifetime.signal.aborted)return;
    // Synchronous edits return the authoritative new revision: no extra GET race.
    if(result && "locked_fields" in result)adopt(result);
    else if(!await load()){emit("saved");return;}
    notice.value=t(message);emit("saved");
  }catch(cause){
    if(!lifetime.signal.aborted){
      error.value=errorMessage(cause);
      if(cause && typeof cause==="object" && "status" in cause && cause.status===409)reloadRequired.value=true;
    }
  }finally{pending.value=false;}
}
async function save(){
  if(!value.value)return;
  const changes:Record<string,unknown>={};
  const original=snapshot(value.value);
  try{
    for(const field of allFields){
      if(draft.value[field]===original[field])continue;
      if(structuredFields.includes(field as typeof structuredFields[number])) changes[field]=JSON.parse(draft.value[field]);
      else if(field==="season_number" || field==="episode_number") changes[field]=draft.value[field] ? Number(draft.value[field]) : null;
      else changes[field]=field==="title" ? draft.value[field].trim() : draft.value[field] || null;
    }
  }catch{error.value=t("metadata.invalidJson");return;}
  const payload={expected_revision:value.value.revision,changes,locked_fields:[...new Set([...locks.value,...Object.keys(changes)])],locked:false};
  await mutate(()=>metadata.update(props.itemId,payload));
}
async function search(){
  if(!value.value || !canIdentify.value || !searchQuery.value.trim())return;
  searchRequest?.abort();const controller=new AbortController();searchRequest=controller;
  searchLoading.value=true;searched.value=false;error.value="";matches.value=[];
  try{const result=await metadata.search(searchQuery.value.trim(),value.value.kind === "movie" ? "movie" : "series",value.value.metadata_locale,provider.value,controller.signal);controller.signal.throwIfAborted();matches.value=result;searched.value=true;}
  catch(cause){if(!controller.signal.aborted)error.value=errorMessage(cause);}
  finally{if(!controller.signal.aborted)searchLoading.value=false;}
}
async function identify(candidate:Awaited<ReturnType<typeof metadata.search>>[number]){
  if(!value.value)return;
  const revision=value.value.revision;
  await mutate(()=>metadata.identify(props.itemId,revision,candidate.provider as "tmdb"|"anidb",candidate.provider_id),"metadata.queued");
}
async function upload(event:Event,role:"poster"|"backdrop"){
  const input=event.target as HTMLInputElement;const file=input.files?.[0];
  if(!value.value || !file)return;
  const revision=value.value.revision;
  await mutate(()=>metadata.uploadImage(props.itemId,role,file,revision));input.value="";
}
async function loadProviders(){
  providerError.value="";
  try{const result=await metadata.providers(lifetime.signal);lifetime.signal.throwIfAborted();providerStatus.value=result;if(!result.tmdb_configured && result.anidb_configured)provider.value="anidb";}
  catch{if(!lifetime.signal.aborted)providerError.value=t("metadata.providersFailed");}
}
onMounted(()=>{void load();if(props.association)void loadProviders();});
onUnmounted(()=>{lifetime.abort();searchRequest?.abort();});
</script>

<template>
  <ModalDialog :label="association ? $t('metadata.correctAssociation') : value ? $t('metadata.editTitle', { title: value.title }) : $t('metadata.edit')" width="lg" :busy="pending" @close="emit('close')">
      <p v-if="value" class="mb-4 text-xs text-muted">{{ $t('metadata.status') }} · {{ te(`metadata.itemStatus.${value.metadata_status}`) ? $t(`metadata.itemStatus.${value.metadata_status}`) : value.metadata_status }} · {{ value.metadata_locale }}</p>
      <div v-if="error" role="alert" class="form-error mb-5"><p>{{ error }}</p><button v-if="reloadRequired" type="button" :disabled="pending || loading" class="mt-3 underline" @click="load">{{ $t('metadata.reload') }}</button></div><p v-if="notice" role="status" class="mb-5 text-sm text-emerald-300">{{ notice }}</p>
      <p v-if="loading" role="status">{{ $t('common.loading') }}</p>
      <button v-else-if="!value" type="button" class="button-secondary" @click="load">{{ $t('common.retry') }}</button>
      <template v-else>
        <fieldset v-if="association && value.can_associate_episode" :disabled="pending || reloadRequired">
          <EpisodeAssociationForm
            :key="value.revision"
            :item="value"
            @conflict="reloadRequired=true;error=t('metadata.conflict')"
            @busy="pending=$event"
            @associated="emit('associated',$event)"
          />
        </fieldset>
        <form v-if="!association" :id="modalFormId" @submit.prevent="save">
          <fieldset :disabled="pending || reloadRequired" class="space-y-5">
            <div class="grid gap-5 sm:grid-cols-2">
              <div v-for="field in visibleTextFields" :key="field" :class="field === 'overview' ? 'sm:col-span-2' : ''" class="space-y-2">
                <label :for="`metadata-${field}`" class="field-label">{{ $t(`metadata.fields.${field}`) }}</label>
                <div class="flex">
                  <MetadataLockButton :label="$t(`metadata.fields.${field}`)" :locked="locks.includes(field) || editedFields.has(field)" :automatic="editedFields.has(field)" @toggle="toggleLock(field)" />
                  <textarea v-if="field === 'overview'" :id="`metadata-${field}`" v-model="draft[field]" rows="4" class="field-input min-w-0 rounded-l-none"></textarea>
                  <input v-else :id="`metadata-${field}`" v-model="draft[field]" :type="field === 'release_date' ? 'date' : field.endsWith('_number') ? 'number' : 'text'" :min="field.endsWith('_number') ? 0 : undefined" :required="field === 'title'" class="field-input min-w-0 rounded-l-none" />
                </div>
              </div>
            </div>
            <details class="rounded-sm border border-outline p-4">
              <summary class="cursor-pointer text-sm font-medium">{{ $t('metadata.advanced') }}</summary>
              <p class="mt-3 text-xs leading-5 text-muted">{{ $t('metadata.advancedHelp') }}</p>
              <div class="mt-5 space-y-5">
                <div class="flex max-w-sm">
                  <MetadataLockButton :label="$t('metadata.order')" :locked="locks.includes('order')" @toggle="toggleLock('order')" />
                  <span class="field-input rounded-l-none text-sm">{{ $t('metadata.order') }}</span>
                </div>
                <div v-for="field in hiddenNumberingLocks" :key="field" class="flex max-w-sm">
                  <MetadataLockButton :label="$t(`metadata.fields.${field}`)" :locked="locks.includes(field)" @toggle="toggleLock(field)" />
                  <span class="field-input rounded-l-none text-sm">{{ $t(`metadata.fields.${field}`) }}</span>
                </div>
                <div v-for="field in structuredFields" :key="field" class="space-y-2">
                  <label :for="`metadata-${field}`" class="field-label">{{ $t(`metadata.fields.${field}`) }}</label>
                  <div class="flex">
                    <MetadataLockButton :label="$t(`metadata.fields.${field}`)" :locked="locks.includes(field) || editedFields.has(field)" :automatic="editedFields.has(field)" @toggle="toggleLock(field)" />
                    <textarea :id="`metadata-${field}`" v-model="draft[field]" rows="5" class="field-input min-w-0 rounded-l-none font-mono text-sm" :spellcheck="false"></textarea>
                  </div>
                </div>
              </div>
            </details>
            <section class="space-y-3">
              <h3 class="font-semibold">{{ $t('metadata.images') }}</h3>
              <div class="grid gap-4 sm:grid-cols-2">
                <div v-for="role in (['poster', 'backdrop'] as const)" :key="role" class="space-y-2">
                  <label :for="`metadata-image-${role}`" class="field-label">{{ $t(`metadata.${role}`) }}</label>
                  <div class="flex">
                    <MetadataLockButton :label="$t(`metadata.${role}`)" :locked="locks.includes(role)" @toggle="toggleLock(role)" />
                    <input :id="`metadata-image-${role}`" type="file" accept="image/jpeg,image/png,image/webp" :disabled="!!dirty" class="field-input min-w-0 rounded-l-none text-sm text-muted file:mr-3 file:rounded-sm file:border-0 file:bg-surface-raised file:px-3 file:py-2 file:text-white" @change="upload($event, role)" />
                  </div>
                </div>
              </div>
            </section>
          </fieldset>
        </form>
        <p v-if="association && !canIdentify && !value.can_associate_episode" class="text-sm text-muted">{{ $t('metadata.associationUnsupported') }}</p>
        <fieldset v-if="association && canIdentify" :disabled="pending || reloadRequired" class="space-y-5">
          <p v-if="providerError" role="alert" class="form-error">{{ providerError }} <button type="button" class="underline" @click="loadProviders">{{ $t('common.retry') }}</button></p>
          <section v-if="canIdentify" class="space-y-4"><h3 class="font-semibold">{{ $t('metadata.identify') }}</h3><p v-if="providerStatus && !hasProvider" class="text-sm text-muted">{{ $t('metadata.providerUnavailable') }}</p><label v-if="providerStatus?.tmdb_configured && providerStatus?.anidb_configured" class="block space-y-2"><span class="field-label">{{ $t('metadata.provider') }}</span><select v-model="provider" class="field-input"><option value="tmdb">TMDB</option><option value="anidb">AniDB</option></select></label><form class="flex flex-wrap gap-3" @submit.prevent="search"><label for="metadata-query" class="sr-only">{{ $t('discovery.title') }}</label><input id="metadata-query" v-model="searchQuery" type="search" class="field-input min-w-0 flex-1" required maxlength="200" /><button type="submit" :disabled="searchLoading || !hasProvider" class="button-secondary">{{ $t('discovery.action') }}</button></form><p v-if="searchLoading" role="status">{{ $t('common.loading') }}</p><p v-if="searched && !matches.length" role="status" class="text-sm text-muted">{{ $t('metadata.noMatches') }}</p><ul class="space-y-3"><li v-for="candidate in matches" :key="`${candidate.provider}:${candidate.provider_id}`" class="rounded-sm border border-outline p-4"><div class="flex items-start justify-between gap-4"><div><p class="font-medium">{{ candidate.title }} <span class="text-muted">{{ candidate.year }}</span></p><p class="mt-1 text-xs text-muted">{{ candidate.provider }} · {{ candidate.provider_id }}</p></div><button type="button" class="button-secondary" @click="identify(candidate)">{{ $t('metadata.identifyAction') }}</button></div><p v-if="candidate.overview" class="mt-3 text-sm leading-6 text-muted">{{ candidate.overview }}</p></li></ul></section>
          <div class="flex flex-wrap items-center gap-3">
            <RouterLink to="/dashboard/jobs" class="text-sm text-primary-300">{{ $t('metadata.viewJobs') }} →</RouterLink>
          </div>
        </fieldset>
      </template>
    <template #footer>
      <button type="button" :disabled="pending" class="button-secondary" @click="emit('close')">{{ $t('common.cancel') }}</button>
      <button v-if="value && !association" type="submit" :form="modalFormId" :disabled="pending || loading || reloadRequired || !dirty" class="button-primary">{{ $t('common.save') }}</button>
    </template>
  </ModalDialog>
</template>
