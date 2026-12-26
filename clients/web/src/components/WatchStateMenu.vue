<script setup lang="ts">
import IssueDialog from "./IssueDialog.vue";
import SegmentAction from "./SegmentAction.vue";

const reporting=ref(false);

import { computed, nextTick, ref, shallowRef, watch } from "vue";
import { useI18n } from "vue-i18n";
import { type ItemCard, type ItemDetail, items } from "@/api/client";
import MetadataEditor from "@/components/MetadataEditor.vue";
import ModalDialog from "@/components/ModalDialog.vue";
import { useUser } from "@/composables/useUser";
import MetadataActionList, { type MetadataActionItem } from "./MetadataActionList.vue";
import PosterMenu, { posterAction } from "./PosterMenu.vue";
import WatchlistButton from "./WatchlistButton.vue";

const props=defineProps<{seasonLabel?:string;itemId:number;kind:ItemCard["kind"];watched:boolean;stateRevision:number;direct?:boolean;poster?:string|null;durationSeconds?:number|null}>();
const emit=defineEmits<{changed:[]}>();
const {t}=useI18n();
const { isAdmin } = useUser();
const canEdit = computed(() => isAdmin.value && !props.direct && !props.seasonLabel);
const editor = ref<"edit" | "associate" | null>(null);
type MenuItem = MetadataActionItem & Pick<ItemDetail, "in_watchlist" | "playable_file_id" | "followed_tmdb_id" | "metadata_locale">;
const actionItem = shallowRef<MenuItem>();
const needsDetails = computed(() => canEdit.value || !["collection", "season"].includes(props.kind));
const loadFailed = ref(false);
const metadataPending = ref(false);
const followTarget = computed(() => {
  const item = actionItem.value;
  if (!item || (item.kind !== "movie" && item.kind !== "series")) return;
  const id = item.followed_tmdb_id ?? (!item.playable_file_id && Number(item.provider_ids?.tmdb));
  if (id && Number.isSafeInteger(id) && id > 0) return { kind: item.kind, tmdb_id: id };
});
watch(() => props.itemId, () => {
  editor.value = null;
  menuOpen.value = false;
  actionItem.value = undefined;
  metadataPending.value = false;
});
const posterMenu = ref<InstanceType<typeof PosterMenu>>();
function dismissMenu() {
  posterMenu.value?.dismissMenu();
}
function editFromMenu() {
  dismissMenu();
  editor.value = "edit";
}
function savedMetadata() {
  editor.value = null;
  emit("changed");
}
const menuOpen = ref(false);
defineExpose({ openMenu() { if (!menuOpen.value) void posterMenu.value?.toggleMenu(); } });
const currentWatched=ref(props.watched);
const watchLabel = computed(() => t(currentWatched.value ? "items.markUnwatched" : "items.markWatched"));
const revision=ref(props.stateRevision);
const pending=ref(false);
const error=ref("");
const bulk=computed(()=>["series","season","collection"].includes(props.kind));
const dialog=ref(false);
const targetWatched=ref(true);
const preview=ref<{count:number;revision_token:string}|null>(null);
watch(()=>[props.itemId,props.watched,props.stateRevision],()=>{currentWatched.value=props.watched;revision.value=props.stateRevision;error.value="";});
watch(menuOpen, async (open, _, cleanup) => {
  if (!open) return;
  error.value = "";
  loadFailed.value = false;
  actionItem.value = undefined;
  if (!needsDetails.value) return;
  const request = new AbortController();
  cleanup(() => request.abort());
  try {
    const { id, kind, title, season_number, episode_number, provider_ids, metadata_status,
      association_detached, in_watchlist, playable_file_id, followed_tmdb_id, metadata_locale }
      = await items.get(props.itemId, request.signal);
    if (request.signal.aborted) return;
    actionItem.value = { id, kind, title, season_number, episode_number, provider_ids, metadata_status,
      association_detached, in_watchlist, playable_file_id, followed_tmdb_id, metadata_locale };
  } catch {
    if (request.signal.aborted) return;
    loadFailed.value = true;
  }
  await nextTick();
  posterMenu.value?.positionMenu();
});
function failure(cause:unknown) {
  return cause && typeof cause==="object" && "status" in cause && cause.status===409 ? t("items.stateConflict") : t("items.stateFailed");
}
async function previewBulk(watched:boolean) {
  if(pending.value) return;
  targetWatched.value=watched;dialog.value=true;preview.value=null;pending.value=true;error.value="";
  dismissMenu();
  try { const result=await items.bulkWatched(props.itemId,watched);preview.value={count:result.count,revision_token:result.revision_token}; }
  catch(cause){error.value=failure(cause);}
  finally{pending.value=false;}
}
async function setWatched(watched:boolean) {
  if(bulk.value) {await previewBulk(watched);return;}
  if(pending.value) return;
  pending.value=true;error.value="";
  dismissMenu();
  try{const state=await items.setWatched(props.itemId,watched,revision.value);currentWatched.value=state.watched;revision.value=state.state_revision;emit("changed");}
  catch(cause){
    error.value=failure(cause);
    if(cause && typeof cause==="object" && "status" in cause && cause.status===409){
      const item=await items.get(props.itemId).catch(()=>null);
      if(item){currentWatched.value=item.watched;revision.value=item.state_revision;}
    }
  } finally{pending.value=false;}
}
async function confirmBulk() {
  if(pending.value || !preview.value) return;
  pending.value=true;error.value="";
  try{await items.bulkWatched(props.itemId,targetWatched.value,preview.value.revision_token);currentWatched.value=targetWatched.value;dialog.value=false;emit("changed");}
  catch(cause){error.value=failure(cause);preview.value=null;}
  finally{pending.value=false;}
}
</script>

<template>
  <div class="relative">
    <button v-if="direct" type="button" class="button-icon" :class="{ 'text-primary-300 border-primary-400/40': currentWatched }" :title="watchLabel" :aria-label="watchLabel" :disabled="pending" :aria-busy="pending" @click="setWatched(!currentWatched)">
      <svg aria-hidden="true" class="size-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9" /><path d="m8 12 2.5 2.5 5.5-5.5" /></svg>
    </button>
    <button v-if="canEdit" type="button" class="poster-edit left-0" :class="posterAction"
      :aria-label="$t('metadata.edit')" :title="$t('metadata.edit')" aria-haspopup="dialog"
      @click="menuOpen=false; editor='edit'">
      <svg aria-hidden="true" class="size-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m15 5 4 4M4 20l4.5-1 11-11a2.8 2.8 0 0 0-4-4l-11 11L4 20Z" /></svg>
    </button>
    <MetadataEditor v-if="canEdit && editor" :key="editor" :item-id="itemId" :poster="poster"
      :duration-seconds="durationSeconds" :association="editor === 'associate'"
      @associate="editor='associate'" @close="editor=null" @saved="savedMetadata" @associated="savedMetadata" />
    <IssueDialog v-if="reporting" :item-id="itemId" :file-id="actionItem?.playable_file_id" @close="reporting=false" />
    <PosterMenu v-if="!direct" ref="posterMenu" v-model="menuOpen" :inline="!!seasonLabel"
      :label="seasonLabel ? $t('items.seasonActions',{name:seasonLabel}) : $t(canEdit ? 'metadata.actions' : 'items.watchActions')" :title="canEdit ? $t('metadata.actions') : watchLabel"
      :disabled="metadataPending" :busy="pending || metadataPending" :keep-mounted="canEdit && !!actionItem">
        <button v-if="menuOpen" type="button" :disabled="pending" class="watch-state-action block w-full px-3 py-3 text-left text-sm hover:bg-white/5 disabled:opacity-50" @click="setWatched(!currentWatched)">{{ seasonLabel ? $t(currentWatched ? 'items.seasonUnwatched' : 'items.seasonWatched') : watchLabel }}</button>
        <SegmentAction v-if="menuOpen && seasonLabel && isAdmin" :item-id="itemId" @dismiss="dismissMenu" />
        <button type="button" v-if="menuOpen && actionItem?.playable_file_id && (kind==='episode' || kind==='movie')" class="block w-full px-3 py-3 text-left text-sm hover:bg-white/5" @click="dismissMenu(); reporting=true">{{ $t("community.report") }}</button>
        <WatchlistButton v-if="menuOpen && actionItem && (actionItem.playable_file_id || followTarget)" menu
          :media-id="actionItem.playable_file_id" :target="followTarget" :language="actionItem.metadata_locale"
          :in-watchlist="actionItem.in_watchlist" @updated="dismissMenu(); emit('changed')" />
        <p v-if="menuOpen && loadFailed" role="alert" class="px-3 py-2 text-sm text-red-200">{{ $t('reader.failed') }}</p>
        <p v-else-if="menuOpen && needsDetails && !actionItem" role="status" class="px-3 py-2 text-sm text-muted">{{ $t('common.loading') }}</p>
        <button v-if="menuOpen && canEdit && kind === 'episode'" type="button" aria-haspopup="dialog" :disabled="pending"
          class="block w-full px-3 py-3 text-left text-sm hover:bg-white/5 disabled:opacity-50"
          @click="editFromMenu">{{ $t('metadata.edit') }}</button>
        <MetadataActionList v-if="canEdit && actionItem" :item="actionItem" :open="menuOpen"
          v-model:pending="metadataPending" @dismiss="dismissMenu" @associate="editor='associate'"
          @detached="savedMetadata" @failed="error=$event" />
    </PosterMenu>
    <p v-if="direct && error && !dialog" role="alert" class="mt-2 text-sm text-red-200">{{ error }}</p>
    <Teleport to="body"><div v-if="!direct && error && !dialog" role="alert" :style="posterMenu?.menuPosition" class="fixed z-[70] w-60 rounded-sm bg-surface p-3 text-xs leading-relaxed text-red-200"><p>{{ error }}</p><button type="button" class="mt-3 underline" @click="error=''">{{ $t('common.close') }}</button></div></Teleport>
    <ModalDialog v-if="dialog" :label="$t('items.bulkTitle')" width="sm" :busy="pending" @close="dialog=false">
      <div class="space-y-4">
        <p v-if="pending" role="status" class="text-sm text-muted">{{ $t('common.loading') }}</p>
        <p v-if="preview" class="text-sm leading-6">{{ $t(targetWatched ? 'items.bulkWatched' : 'items.bulkUnwatched',{count:preview.count}) }}</p>
        <p v-if="error" role="alert" class="form-error">{{ error }}</p>
      </div>
      <template #footer>
          <button type="button" :disabled="pending" class="button-secondary" @click="dialog=false">{{ $t('common.cancel') }}</button>
          <button v-if="!preview && !pending" type="button" class="button-secondary" @click="previewBulk(targetWatched)">{{ $t('common.retry') }}</button>
          <button v-if="preview" type="button" :disabled="pending || preview.count===0" class="button-primary" @click="confirmBulk">{{ $t('items.confirm') }}</button>
      </template>
    </ModalDialog>
  </div>
</template>
