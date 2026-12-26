<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import { useRoute, useRouter } from "vue-router";
import { type ItemCard, type ItemDetail, items, type MediaFile, media } from "@/api/client";
import AnalysisBadge from "@/components/AnalysisBadge.vue";
import BackLink from "@/components/BackLink.vue";
import ItemCredits from "@/components/ItemCredits.vue";
import ItemHeading from "@/components/ItemHeading.vue";
import ItemMetadataActions from "@/components/ItemMetadataActions.vue";
import LoadingSkeleton from "@/components/LoadingSkeleton.vue";
import MediaIssues from "@/components/MediaIssues.vue";
import MediaList from "@/components/MediaList.vue";
import MediaRow from "@/components/MediaRow.vue";
import MenuBar from "@/components/MenuBar.vue";
import MetadataEditor from "@/components/MetadataEditor.vue";
import PlaybackTrackOptions, { type TrackSelection } from "@/components/PlaybackTrackOptions.vue";
import PosterImage from "@/components/PosterImage.vue";
import PosterOverlay from "@/components/PosterOverlay.vue";
import PosterProgress from "@/components/PosterProgress.vue";
import SeasonTab from "@/components/SeasonTab.vue";
import SeriesStatusBanner from "@/components/SeriesStatusBanner.vue";
import StarRating from "@/components/StarRating.vue";
import TrailerButton from "@/components/TrailerButton.vue";
import UnavailableButton from "@/components/UnavailableButton.vue";
import WatchedBadge from "@/components/WatchedBadge.vue";
import WatchlistButton from "@/components/WatchlistButton.vue";
import WatchStateMenu from "@/components/WatchStateMenu.vue";
import { useCatalogueRefresh } from "@/composables/useActivity";
import { useDelayedLoading } from "@/composables/useDelayedLoading";
import { useUser } from "@/composables/useUser";
import { formatTime } from "@/services/playerUi";
import { isPlaybackContainer, playbackLabel } from "@/services/posterPlayback";

const {t}=useI18n();
const route=useRoute();
const router=useRouter();
const {isAdmin}=useUser();
const item=ref<ItemDetail|null>(null);
const loading=ref(true);
// The originating card knows the aspect ratio before the detail request finishes.
const previewKind = computed(() => {
  if (route.params.number != null) return "episode";
  if (item.value?.id === Number(route.params.id)) return item.value.kind;
  const state = router.options?.history.state;
  if (state?.previewId === Number(route.params.id) && typeof state.previewKind === "string") return state.previewKind;
  return undefined;
});
const error=ref("");
const revision=ref(0);
const editing=ref(false);
const associating=ref(false);
const seasons=ref<ItemCard[]>([]);
const seasonsMore=ref(false);
const seasonsLoading=ref(false);
const seasonsError=ref("");
const selectedSeason=ref<number|null>(null);
const deepSeason=ref<ItemCard|null>(null);
const displaySeasons=computed(()=>deepSeason.value && !seasons.value.some(season=>season.id===deepSeason.value?.id) ? [...seasons.value,deepSeason.value] : seasons.value);
let seasonSelectionRevision=0;
const reported=ref<number[]>([]);
const children=ref<ItemCard[]>([]);
const firstCollection = computed(() => item.value?.collections?.[0]);
const collectionItems = ref<ItemCard[]>([]);
watch(firstCollection, async (collection, previous, onCleanup) => {
  if (collection?.id !== previous?.id) collectionItems.value = [];
  if (!collection?.id) return;
  const controller = new AbortController();
  onCleanup(() => controller.abort());
  try {
    const members = await items.list({ collection_id: collection.id, limit: 24 }, controller.signal);
    if (!controller.signal.aborted) collectionItems.value = members;
  } catch {
    // The collection page remains accessible even if its preview fails.
    if (!controller.signal.aborted) collectionItems.value = [];
  }
});
const childrenLoading=ref(false);
const childrenError=ref("");
const hasNext=ref(false);
const continuation=ref<Awaited<ReturnType<typeof items.continuation>>|null>(null);
const continuationError=ref("");
let itemRequest:AbortController|undefined;
let childrenRequest:AbortController|undefined;
const page=computed(()=>Math.max(1,Math.min(1000000,Math.floor(Number(route.query.page)||1))));
const poster=computed(()=>items.artworkUrl(item.value?.poster_url));
const seriesPoster=computed(()=>item.value?.kind==="episode" ? item.value.series_preview?.poster_url : null);
const covers=computed(()=>item.value?.kind==="collection" && !poster.value
  ? children.value.flatMap(child=>child.poster_url ? [items.artworkUrl(child.poster_url) as string] : []).slice(0,4)
  : []);
const backdrop=computed(()=>items.artworkUrl(item.value?.backdrop_url));
const playable=computed(()=>isPlaybackContainer(item.value) ? continuation.value?.status === "ready" ? continuation.value.item : null : item.value?.availability === "available" && item.value.playable_file_id ? item.value : null);
const playableFileId = computed(() => playable.value?.playable_file_id);
const trackFile = ref<MediaFile>();
const tracks = ref<TrackSelection>({});
const tracksError = ref(false);
const tracksRetry = ref(0);
watch(playableFileId, () => {
  trackFile.value = undefined;
  tracks.value = {};
}, { flush: "sync" });
watch([playableFileId, tracksRetry], async ([id], _, onCleanup) => {
  if (!id) return;
  const controller = new AbortController();
  onCleanup(() => controller.abort());
  tracksError.value = false;
  try {
    const result = await media.getMediaFile(id, controller.signal);
    if (!controller.signal.aborted && playableFileId.value === id) trackFile.value = result;
  } catch {
    if (!controller.signal.aborted) tracksError.value = true;
  }
});
const position = computed(() => continuation.value?.status === "ready" ? continuation.value.position_seconds : playable.value?.position_seconds ?? 0);
const canResume = computed(() => playable.value?.resume_active && position.value > 0);
const playLabel = computed(() => {
  const label = t(playbackLabel(item.value, playable.value));
  return canResume.value ? label + " " + formatTime(position.value) : label;
});
const playLocation=computed(()=>({name:"player",params:{id:String(playable.value?.playable_file_id)},query:{...tracks.value,item:String(playable.value?.id),position:String(position.value),returnTo:route.fullPath}}));
const childrenParent=computed(()=>item.value?.kind === "series" ? selectedSeason.value : item.value?.kind === "season" ? item.value.id : null);
const hasChildren=computed(()=>isPlaybackContainer(item.value));
async function selectSeasonFromQuery(signal:AbortSignal){
  const selection=++seasonSelectionRevision;
  const parent=item.value?.id;
  if (item.value?.episode_layout === "direct" || (item.value?.episode_layout === "mixed" && route.query.season === "direct")) {
    selectedSeason.value = item.value.id;
    deepSeason.value = null;
    return;
  }
  const episode = continuation.value?.item?.kind === "episode" ? continuation.value.item : null;
  const candidates = new Set([Number(route.query.season), episode?.parent_id]);
  let chosen: ItemCard | undefined;
  for (const id of candidates) {
    if (!id || id === parent || !Number.isInteger(id) || id < 1) continue;
    chosen = seasons.value.find(season => season.id === id);
    if (chosen) break;
    const result = await items.get(id, signal).catch(() => null);
    signal.throwIfAborted();
    if (selection !== seasonSelectionRevision) return;
    if (result?.kind === "season" && result.parent_id === parent) {
      chosen = result;
      break;
    }
  }
  if (!chosen && episode?.season_number != null) {
    chosen = seasons.value.find(season => season.season_number === episode.season_number);
  }
  if(signal.aborted || selection!==seasonSelectionRevision)return;
  deepSeason.value=chosen && !seasons.value.some(season=>season.id===chosen?.id) ? chosen : null;
  selectedSeason.value=chosen?.id ?? seasons.value.find(season=>(season.season_number||0)>0)?.id ?? seasons.value[0]?.id ?? null;
}
async function openAssociatedItem(itemId:number){
  associating.value=false;
  if (itemId === item.value?.id) { revision.value++; return; }
  await router.replace({name:"item-detail",params:{id:itemId},query:route.query.returnTo ? {returnTo:route.query.returnTo} : {}});
}
async function loadSeasons(append=false){
  const current = item.value;
  const controller = itemRequest;
  if(!current || !controller || (append && seasonsLoading.value)) return;
  seasonsLoading.value=true;seasonsError.value="";
  try{
    const rows=await items.list({parent_id:current.id,kind:"season",skip:append ? seasons.value.length : 0,limit:51},controller.signal);
    controller.signal.throwIfAborted();
    seasonsMore.value=rows.length>50;
    seasons.value=append ? [...seasons.value,...rows.slice(0,50)] : rows.slice(0,50);
  }catch(cause){if(!controller.signal.aborted) seasonsError.value=cause instanceof Error ? cause.message : t("items.loadFailed");}
  finally{if(itemRequest===controller)seasonsLoading.value=false;}
}
const liveRevision = ref(0);
const detailBusy = ref(false);
watch([()=>route.params.id,revision,liveRevision,()=>route.params.number],async(nextValues,previous,onCleanup)=>{
  const background = previous.length > 0 && nextValues[2] !== previous[2] && nextValues[0] === previous[0] && nextValues[1] === previous[1] && nextValues[3] === previous[3];
  detailBusy.value=true;
  const controller=new AbortController();itemRequest=controller;onCleanup(()=>controller.abort());
  const changedItem=!item.value || nextValues[0] !== previous[0] || nextValues[3] !== previous[3];
  loading.value=changedItem;error.value="";if(!background)continuation.value=null;continuationError.value="";
  if(changedItem){editing.value=false;associating.value=false;selectedSeason.value=null;deepSeason.value=null;seasons.value=[];seasonsMore.value=false;}
  try{
    const result = route.params.number != null
      ? await items.seasonEpisode(Number(route.params.id), Number(route.params.number), controller.signal)
      : await items.get(Number(route.params.id),controller.signal);
    controller.signal.throwIfAborted();item.value=result;
    const seasonsRequest = result.kind === "series" && result.episode_layout !== "direct" ? loadSeasons() : null;
    if (result.kind === "series" && result.episode_layout === "direct") {
      seasons.value = [];
      deepSeason.value = null;
      selectedSeason.value = result.id;
    }
    if(isPlaybackContainer(result)) {
      try{const next=await items.continuation(result.id,"continue",controller.signal);controller.signal.throwIfAborted();continuation.value=next;}
      catch{if(!background && !controller.signal.aborted) continuationError.value=t(result.kind === "collection" ? "items.collectionContinuation.failed" : "items.continuationFailed");}
    }
    if (seasonsRequest) {
      await seasonsRequest;
      controller.signal.throwIfAborted();
      await selectSeasonFromQuery(controller.signal);
    }
  }catch{if(!background && !controller.signal.aborted)error.value=t("items.loadFailed");}
  finally{if(!controller.signal.aborted){loading.value=false;detailBusy.value=false;}}
},{immediate:true});
const showChildrenSkeleton = useDelayedLoading(childrenLoading, () => children.value.length > 0);
const childrenBusy = ref(false);
useCatalogueRefresh(() => {
  if(item.value && !error.value) liveRevision.value++;
}, computed(() => detailBusy.value || childrenBusy.value || seasonsLoading.value || editing.value || associating.value));
watch([()=>item.value?.id,childrenParent,page,revision,liveRevision],async(next,previous,onCleanup)=>{
  const background = previous.length > 0 && next[4] !== previous[4] && next.slice(0,4).every((v,i)=>v===previous[i]);
  const controller=new AbortController();childrenRequest=controller;onCleanup(()=>controller.abort());
  childrenError.value="";
  if(!hasChildren.value || (item.value?.kind!=="collection" && !childrenParent.value)){children.value=[];childrenBusy.value=false;childrenLoading.value=false;hasNext.value=false;return;}
  childrenBusy.value=true;
  childrenLoading.value=!background;
  try{
    const result=await items.list({...(item.value?.kind==="collection" ? {collection_id:item.value.id} : {parent_id:childrenParent.value ?? undefined,kind:"episode" as const}),skip:(page.value-1)*48,limit:49},controller.signal);
    controller.signal.throwIfAborted();hasNext.value=result.length>48;children.value=result.slice(0,48);
  }catch{if(!background && !controller.signal.aborted)childrenError.value=t("items.loadFailed");}
  finally{if(!controller.signal.aborted){childrenLoading.value=false;childrenBusy.value=false;}}
},{immediate:true});
watch(()=>route.query.season,async(_,__,onCleanup)=>{
  if(item.value?.kind!=="series")return;
  const controller=new AbortController();onCleanup(()=>controller.abort());
  try{await selectSeasonFromQuery(itemRequest ? AbortSignal.any([controller.signal,itemRequest.signal]) : controller.signal);}catch{ /* obsolete selection */ }
});
onUnmounted(()=>{itemRequest?.abort();childrenRequest?.abort();});
</script>

<template>
  <div class="min-h-screen bg-background">
    <MenuBar />
    <main id="main-content">
      <div v-if="loading" class="page-shell">
        <BackLink class="mb-5" />
        <LoadingSkeleton layout="detail" :kind="previewKind" />
      </div>
      <div v-else-if="error" role="alert" class="page-shell empty-state"><p class="mb-4 text-red-200">{{ error }}</p><button type="button" class="button-secondary" @click="revision++">{{ $t('common.retry') }}</button></div>
      <template v-else-if="item">
        <div class="relative overflow-hidden">
          <img v-if="backdrop" :src="backdrop" alt="" class="pointer-events-none absolute inset-0 size-full object-cover object-top opacity-20" />
          <div class="pointer-events-none absolute inset-0 bg-linear-to-t from-background via-background/60 to-transparent"></div>
          <div class="page-shell relative">
            <BackLink class="mb-5" :fallback="item.parent_id ? '/items/' + item.parent_id : '/'" />
            <div class="detail-intro">
              <div class="detail-poster">
                <div class="group/poster relative block overflow-hidden rounded-sm bg-black" :class="item.kind === 'episode' && !seriesPoster ? 'aspect-video' : 'aspect-2/3'">
                  <PosterImage eager v-if="!covers.length" :src="seriesPoster ? items.artworkUrl(seriesPoster) : poster" :alt="seriesPoster ? item.series_preview?.title || item.title : item.title" />
                  <div v-else class="grid size-full gap-0.5" :class="covers.length>=4?'grid-cols-2 grid-rows-2':'grid-cols-1'">
                    <img v-for="(cover,index) in covers" :key="index" :src="cover" alt="" class="size-full min-h-0 object-cover" />
                  </div>
                  <PosterOverlay full-poster v-if="playable" :to="playLocation" :label="playLabel" />
                  <PosterProgress v-if="['movie', 'episode'].includes(item.kind) && item.resume_active" :percent="item.progress_percent" />
                  <AnalysisBadge v-if="!item.remote" :item-id="item.id" :file-id="item.playable_file_id" />
                  <WatchedBadge v-if="item.watched" class="right-2" />
                  <SeriesStatusBanner v-if="item.kind === 'series'" :status="item.series_status" />
                </div>
              </div>
              <div class="min-w-0 flex-1 space-y-5">
                <p v-if="item.kind === 'season'" class="text-xs uppercase tracking-widest text-muted">{{ $t('items.kind.season') }}</p>
                <ItemHeading :item="item">
                  <template v-if="!item.remote && item.kind !== 'collection'" #default>
                    <StarRating :key="item.id" :item-id="item.id" :title="item.title" :stars="item.my_rating" @saved="item.my_rating=$event" />
                  </template>
                </ItemHeading>
                <div class="flex flex-wrap items-start gap-3">
                  <RouterLink v-if="playable" :to="playLocation" class="button-primary"><svg aria-hidden="true" class="size-5" viewBox="0 0 24 24" fill="currentColor"><path d="M9 5v14l11-7z"/></svg>{{ playLabel }}</RouterLink>
                  <RouterLink v-if="canResume" class="button-secondary" :to="{ ...playLocation, query: { ...playLocation.query, position: '0' } }">{{ t("mediaDetail.restart") }}</RouterLink>
                  <UnavailableButton v-else-if="continuation?.status === 'missing' || continuation?.status === 'upcoming' || (!hasChildren && item.availability !== 'available')" />
                  <TrailerButton v-if="item.trailer" :key="item.id" :trailer="item.trailer" :title="item.title" />
                  <WatchlistButton v-if="item.followed_tmdb_id && (item.kind === 'movie' || item.kind === 'series')" :key="item.id"
                    :target="{kind: item.kind, tmdb_id: item.followed_tmdb_id}" :language="item.metadata_locale"
                    :in-watchlist="item.in_watchlist" @updated="item.in_watchlist=$event; if (!$event) item.followed_tmdb_id=null" />
                  <WatchlistButton v-else-if="item.playable_file_id" :media-id="item.playable_file_id" :in-watchlist="item.in_watchlist" @updated="item.in_watchlist=$event" />
                  <WatchStateMenu v-if="!item.remote" direct :item-id="item.id" :kind="item.kind" :watched="item.watched" :state-revision="item.state_revision" @changed="revision++" />
                  <button v-if="isAdmin && !item.remote" type="button" class="button-icon" :aria-label="$t('metadata.edit')" :title="$t('metadata.edit')" @click="editing=true">
                    <svg aria-hidden="true" class="size-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m15 5 4 4M4 20l4.5-1 11-11a2.8 2.8 0 0 0-4-4l-11 11L4 20Z" /></svg>
                  </button>
                  <ItemMetadataActions v-if="isAdmin && !item.remote" :key="item.id" :item="item" @associate="associating=true" @detached="revision++" />
                </div>
                <p v-if="item.tagline" class="text-base italic text-gray-300">{{ item.tagline }}</p>
                <p v-if="item.overview" class="max-w-3xl whitespace-pre-line text-sm leading-7 text-gray-300">{{ item.overview }}</p>
                  <MediaIssues v-if="!item.remote && item.kind!=='collection'" :key="item.id" :item-id="item.id" :title="item.title" :file-id="item.playable_file_id" :container="['series','season'].includes(item.kind)" @reported="reported=$event"/>
                <section v-if="playableFileId" class="max-w-2xl" :aria-label="$t('items.playbackOptions')">
                  <RouterLink v-if="playable && playable.id !== item.id"
                    :to="{ name: 'item-detail', params: { id: playable.id }, state: {previewId:playable.id,previewKind:playable.kind}, query: { returnTo: route.fullPath } }"
                    class="mb-2 inline-block text-sm font-medium hover:underline">
                    <span v-if="playable.episode_number != null">{{ $t(playable.season_number == null ? 'items.episodeLabel' : 'items.episodeNumber', { season: playable.season_number, episode: playable.episode_number }) }} · </span>{{ playable.title }}
                  </RouterLink>
                  <PlaybackTrackOptions v-if="trackFile" v-model="tracks" :file="trackFile" />
                  <p v-else-if="tracksError" role="alert" class="text-sm text-red-200">
                    {{ $t('mediaDetail.loadFailed') }}
                    <button type="button" class="ml-2 underline" @click="tracksRetry++">{{ $t('common.retry') }}</button>
                  </p>
                  <LoadingSkeleton v-else layout="tracks" />
                </section>
                <p v-if="continuationError" role="alert" class="text-sm text-red-200">{{ continuationError }}</p>
                <p v-else-if="continuation && continuation.status!=='ready'" class="text-sm text-muted">{{ $t(`items.${item.kind === 'collection' ? 'collectionContinuation' : 'continuation'}.${continuation.status}`) }}<span v-if="continuation.item"> · {{ continuation.item.title }}</span></p>
                <p v-else-if="!playable && item.availability !== 'available' && (item.availability !== 'missing' || item.kind === 'collection')" class="text-sm text-muted">{{ $t(`items.availability.${item.availability}`) }}</p>
                <p v-if="item.multi_episode_file" class="max-w-2xl text-xs leading-5 text-muted">{{ $t('items.multiEpisode') }}</p>
                <RouterLink v-if="item.kind!=='episode' && item.series_id && item.series_id!==item.id" class="inline-block text-sm text-primary-300 hover:underline" :to="`/items/${item.series_id}`">{{ $t('items.viewSeries') }}</RouterLink>
              </div>
            </div>
          </div>
        </div>
        <section v-if="hasChildren" class="page-shell pt-0">
          <h2 class="mb-5 text-xl font-semibold">{{ $t(item.kind==='collection' ? 'items.collectionTitles' : 'items.episodes') }}</h2>
          <nav v-if="item.kind==='series' && displaySeasons.length" class="mb-6 flex flex-wrap items-center gap-2" :aria-label="$t('items.seasons')">
            <SeasonTab v-for="season in displaySeasons" :key="season.id" :season="season" :selected="selectedSeason===season.id" @changed="revision++" />
            <RouterLink v-if="item.episode_layout === 'mixed'" :to="{query:{...route.query,season:'direct',page:undefined}}" class="rounded-sm px-4 py-2 text-sm" :class="selectedSeason===item.id ? 'bg-white/10 text-white' : 'text-muted hover:text-white'" :aria-current="selectedSeason===item.id ? 'page' : undefined">{{ $t('items.directEpisodes') }}</RouterLink>
            <button v-if="seasonsMore" type="button" :disabled="seasonsLoading" class="button-secondary" @click="loadSeasons(true)">{{ $t('items.moreSeasons') }}</button>
          </nav>
          <p v-if="seasonsError || childrenError" role="alert" class="form-error">{{ seasonsError || childrenError }}<button type="button" class="ml-3 underline" @click="revision++">{{ $t('common.retry') }}</button></p>
          <LoadingSkeleton v-else-if="showChildrenSkeleton" :kind="item.kind === 'collection' ? 'movie' : 'episode'" />
          <div v-else-if="children.length" :inert="childrenLoading" class="grid poster-grid"><MediaList :reported="reported" :items="children" :season-context="item.kind==='series' || item.kind==='season'" :show-kind="item.kind==='collection'" @changed="revision++" /></div>
          <p v-else class="empty-state">{{ $t(item.hierarchy_complete ? 'items.noChildren' : 'items.hierarchyPending') }}</p>
          <nav v-if="!showChildrenSkeleton && (page>1 || hasNext)" class="mt-8 flex justify-between gap-4" :aria-label="$t('library.pagination')"><RouterLink v-if="page>1" :to="{query:{...route.query,page:String(page-1)}}" class="button-secondary">← {{ $t('common.previous') }}</RouterLink><span v-else></span><RouterLink v-if="hasNext" :to="{query:{...route.query,page:String(page+1)}}" class="button-secondary">{{ $t('common.next') }} →</RouterLink></nav>
        </section>
        <ItemCredits v-if="item.credits.length && !showChildrenSkeleton" :key="item.id" :credits="item.credits" />
        <div v-if="firstCollection?.id && !showChildrenSkeleton" class="page-shell pt-0">
          <MediaRow v-if="collectionItems.length"
            :key="firstCollection.id"
            :display-name="firstCollection.title"
            :title-to="{path:'/items/'+firstCollection.id, query:{returnTo:route.fullPath}}"
            :items="collectionItems"
            @changed="revision++"
          />
          <RouterLink v-else class="text-xl font-semibold hover:text-primary-300" :to="{path:'/items/'+firstCollection.id, query:{returnTo:route.fullPath}}">{{ firstCollection.title }}</RouterLink>
        </div>

      </template>
    </main>
    <MetadataEditor v-if="editing && isAdmin && item" :key="item.id" :item-id="item.id" :poster="poster" :backdrop="backdrop" @associate="editing=false;associating=true" @close="editing=false" @saved="revision++" />
    <MetadataEditor v-if="associating && isAdmin && item" :key="`association-${item.id}`" :item-id="item.id" :duration-seconds="item.duration_seconds" association @close="associating=false" @saved="associating=false;revision++" @associated="openAssociatedItem" />
  </div>
</template>
