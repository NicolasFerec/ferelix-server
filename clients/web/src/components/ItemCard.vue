<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import type { RouteLocationRaw, Router } from "vue-router";
import { type ItemCard as Card, items } from "@/api/client";
import PosterImage from "@/components/PosterImage.vue";
import PosterProgress from "@/components/PosterProgress.vue";
import WatchedBadge from "@/components/WatchedBadge.vue";
import WatchStateMenu from "@/components/WatchStateMenu.vue";
import { formatReleaseDate } from "@/services/mediaDisplay";
import { isPlaybackContainer, playbackLabel, posterPlayback } from "@/services/posterPlayback";
import AnalysisBadge from "./AnalysisBadge.vue";
import AssociationWarning from "./AssociationWarning.vue";
import CardDetails from "./CardDetails.vue";
import PosterOverlay from "./PosterOverlay.vue";
import SeriesStatusBanner from "./SeriesStatusBanner.vue";

const {locale,t}=useI18n();
const props=defineProps<{item:Card;portrait?:boolean;returnTo?:string;showKind?:boolean;resumeRow?:boolean;seasonContext?:boolean}>();
const remainingMinutes = computed(() => {
  if (!props.resumeRow) return 0;
  const item = props.item;
  const seconds = item.remaining_seconds ?? ((item.duration_seconds ?? 0) - (item.position_seconds ?? 0));
  return Math.max(0, Math.ceil(seconds / 60));
});
const inSeason = computed(() => props.seasonContext && props.item.kind === "episode");
const needsAssociation = computed(() => props.item.metadata_status === 'needs_identification' && (['movie', 'series', 'collection'].includes(props.item.kind) || (props.item.kind === 'episode' && (props.item.season_number == null || props.item.episode_number == null))));
const emit=defineEmits<{changed:[]; opened:[]}>();
const title = computed(() => props.item.series_preview?.title || props.item.title);
const poster = computed(() => items.artworkUrl(props.item.series_preview ? props.item.series_preview.poster_url : props.item.poster_url));
const destination = computed(() => {
  const query = props.returnTo ? { returnTo: props.returnTo } : {};
  if (props.item.remote_movie_id) return { name: "remote-detail", params: { kind: "movie", id: props.item.remote_movie_id }, query };
  if (props.item.remote) return { name: "remote-episode", params: { id: String(props.item.parent_id), number: String(props.item.episode_number) }, query };
  // A collection preview includes the current title. Keep its original back link.
  if (props.returnTo?.split(/[?#]/, 1)[0] === `/items/${props.item.id}`) return props.returnTo;
  return { name: "item-detail", params: { id: String(props.item.id) }, query,
    state: { previewId: props.item.id, previewKind: props.item.kind } };
});

const container = computed(() => props.item.availability === "available" && isPlaybackContainer(props.item));
const playback = computed(() => {
  const item = props.item;
  return item.availability === "available" && item.playable_file_id
    ? posterPlayback(item.playable_file_id, item.id, props.returnTo, item.position_seconds)
    : null;
});
const actionLabel = computed(() => {
  const action = playbackLabel(props.item);
  return playback.value || container.value ? `${t(action)} · ${title.value}` : detailLabel.value;
});
const detailLabel = computed(() => props.item.watched ? `${title.value} · ${t("mediaDetail.watched")}` : title.value);
const pending = ref(false);
let request: AbortController | undefined;
function cancelContinuation() {
  request?.abort();
  pending.value = false;
}
onUnmounted(cancelContinuation);
watch(() => [props.item.id, props.returnTo], cancelContinuation);
async function continueContainer(router: Router) {
  if (!container.value || pending.value) return;
  const controller = new AbortController();
  request = controller;
  pending.value = true;
  let target: RouteLocationRaw = destination.value;
  try {
    const next = await items.continuation(props.item.id, "continue", controller.signal);
    if (next.status === "ready" && next.item && next.media_file_id) {
      target = posterPlayback(next.media_file_id, next.item.id, props.returnTo, next.position_seconds);
    }
  } catch {
    // The detail page provides the episode selector and continuation diagnostics.
  } finally {
    if (!controller.signal.aborted) {
      pending.value = false;
      void router.push(target);
    }
  }
}
</script>

<template>
  <article class="item-card group/card relative min-w-0">
    <div class="poster-surface group/poster relative rounded-sm">
      <RouterLink :to="destination" @click="emit('opened')" :aria-label="detailLabel" class="relative block overflow-hidden rounded-sm bg-black" :class="item.kind === 'episode' && !portrait && !item.series_preview ? 'aspect-video' : 'aspect-2/3'">
        <PosterImage :src="poster" />
        <span v-if="item.availability === 'missing'" class="poster-banner text-orange-300">{{ $t('reader.unavailable') }}</span>
        <span v-else-if="item.availability !== 'available'" class="absolute top-2 group-has-[.poster-banner]/poster:top-10 left-2 max-w-[calc(100%-3.5rem)] group-has-[.poster-surface:hover]/select:left-8 group-has-[.poster-select:hover]/select:left-8 group-focus-within/select:left-8 [@media(hover:none)]:left-8 rounded-sm bg-black/75 px-2 py-1 text-xs text-gray-200">{{ $t(`items.availability.${item.availability}`) }}</span>
        <WatchedBadge v-if="item.watched" :class="needsAssociation ? 'right-12' : 'right-2'" />
        <AnalysisBadge v-if="!item.remote" :item-id="item.id" :file-id="item.playable_file_id" />
        <PosterProgress v-if="item.resume_active" :percent="item.progress_percent" />
      </RouterLink>
      <div v-if="item.availability !== 'missing' && item.kind === 'series' && item.series_status" class="pointer-events-none absolute inset-0 overflow-hidden rounded-sm">
        <SeriesStatusBanner :status="item.series_status" />
      </div>
      <slot v-else-if="item.availability !== 'missing'" name="poster" />
      <PosterOverlay @click="emit('opened')" v-if="playback || container" :to="playback" :label="actionLabel" :pending="pending" @continue="continueContainer($router)" />
      <div v-if="!item.remote && !item.remote_movie_id" class="absolute bottom-1 left-1 right-1"><WatchStateMenu :item-id="item.id" :poster="poster" :duration-seconds="item.duration_seconds" :kind="item.kind" :watched="item.watched" :state-revision="item.state_revision" @changed="emit('changed')" /></div>
    </div>
    <RouterLink :to="destination" @click="emit('opened')" class="@container group/title mt-3 block min-w-0 rounded-sm" :aria-label="detailLabel">
      <h3 class="group-hover/title:underline group-focus-visible/title:underline underline-offset-4 truncate text-sm font-semibold" :title="title">{{ title }}</h3>
      <CardDetails :duration="resumeRow ? null : item.duration_seconds" :score="resumeRow || inSeason ? null : item.tmdb_score">
        <span v-if="showKind">{{ $t('items.kind.'+item.kind) }}</span>
        <span v-if="inSeason || (item.kind==='episode' && item.season_number == null)">{{ $t('items.episodeLabel', { episode: item.episode_number ?? '?' }) }}</span>
        <span v-else-if="item.kind==='episode'">{{ $t('items.episodeNumber',{season:item.season_number ?? '?',episode:item.episode_number ?? '?'}) }}</span>
        <span v-else-if="item.year">{{ item.year }}</span>
        <span v-else-if="!showKind">{{ $t('items.kind.'+item.kind) }}</span>
        <span v-if="remainingMinutes">{{ t("home.remainingMinutes", remainingMinutes) }}</span>
      </CardDetails>
      <time v-if="item.kind==='episode' && !resumeRow && item.release_date" :datetime="item.release_date" class="mt-1 block text-xs text-muted">{{ formatReleaseDate(item.release_date,locale) }}</time>
    </RouterLink>
    <AssociationWarning v-if="needsAssociation" :key="item.id" :item-id="item.id" :duration-seconds="item.duration_seconds" @changed="emit('changed')" />
  </article>
</template>
