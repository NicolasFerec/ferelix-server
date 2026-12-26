<script setup lang="ts">
import { computed } from "vue";
import { useI18n } from "vue-i18n";
import { items, type MediaCardInfo } from "@/api/client";
import PosterImage from "@/components/PosterImage.vue";
import PosterProgress from "@/components/PosterProgress.vue";
import WatchedBadge from "@/components/WatchedBadge.vue";
import { getMediaTitleInfo } from "@/services/mediaDisplay";
import { posterPlayback } from "@/services/posterPlayback";
import AnalysisBadge from "./AnalysisBadge.vue";
import AssociationWarning from "./AssociationWarning.vue";
import CardDetails from "./CardDetails.vue";
import PosterOverlay from "./PosterOverlay.vue";
import WatchStateMenu from "./WatchStateMenu.vue";

const props = defineProps<{ mediaFile: MediaCardInfo; portrait?: boolean; returnTo?: string; sourceLibraryId?: number | string | null; }>();
const needsAssociation = computed(() => props.mediaFile.item_id && props.mediaFile.metadata_status === 'needs_identification' && (props.mediaFile.item_kind === 'movie' || props.mediaFile.item_kind === 'episode'));
const emit=defineEmits<{changed:[]}>();
const { t } = useI18n();
const series = computed(() => props.mediaFile.series_preview);
const poster = computed(() => items.artworkUrl(series.value ? series.value.poster_url : props.mediaFile.poster_url));
const displayInfo = computed(() => {
  if (series.value) return { title: series.value.title, year: null };
  const { title, year, file_name } = props.mediaFile;
  return title ? { title, year } : getMediaTitleInfo(file_name);
});
const destination = computed(() => ({ name: props.mediaFile.item_id ? "item-detail" : "media-detail", params: { id: String(props.mediaFile.item_id || props.mediaFile.id) }, query: {...(props.sourceLibraryId ? { libraryId: String(props.sourceLibraryId) } : {}), ...(props.returnTo ? {returnTo:props.returnTo} : {})} }));
const progress = computed(() => {
  const view = props.mediaFile.user_view;
  const duration = view?.duration_seconds || props.mediaFile.duration;
  if (!view || !duration || view.resume_active === false) return 0;
  return Math.min(100, Math.max(0, 100 * view.position_seconds / duration));
});
const playback = computed(() => posterPlayback(props.mediaFile.id, props.mediaFile.item_id, props.returnTo));
</script>

<template>
  <article class="relative min-w-0">
  <div class="media-card poster-surface group/poster relative min-w-0 rounded-sm">
    <RouterLink :to="destination" :aria-label="(mediaFile.watched ?? mediaFile.user_view?.watched) ? `${displayInfo.title} · ${$t('mediaDetail.watched')}` : displayInfo.title"
      class="relative block overflow-hidden rounded-sm bg-black" :class="mediaFile.item_kind === 'episode' && !portrait && !series ? 'aspect-video' : 'aspect-2/3'">
      <PosterImage :src="poster" />
      <WatchedBadge v-if="mediaFile.watched ?? mediaFile.user_view?.watched" :class="needsAssociation ? 'right-12' : 'right-2'" />
      <AnalysisBadge :item-id="mediaFile.item_id" :file-id="mediaFile.id" />
      <PosterProgress :percent="progress" />
    </RouterLink>
    <PosterOverlay :to="playback" :label="`${t(progress > 0 ? 'mediaDetail.resume' : 'mediaDetail.play')} · ${displayInfo.title}`" />
    <div v-if="mediaFile.item_id" class="absolute bottom-1 left-1 right-1"><WatchStateMenu :item-id="mediaFile.item_id" :kind="mediaFile.item_kind === 'episode' ? 'episode' : 'movie'" :poster="poster" :duration-seconds="mediaFile.duration" :watched="mediaFile.watched ?? mediaFile.user_view?.watched ?? false" :state-revision="mediaFile.state_revision ?? 0" @changed="emit('changed')" /></div>
  </div>
    <RouterLink :to="destination" class="@container group/title mt-3 block min-w-0 rounded-sm" :aria-label="(mediaFile.watched ?? mediaFile.user_view?.watched) ? `${displayInfo.title} · ${$t('mediaDetail.watched')}` : displayInfo.title">
      <h3 class="group-hover/title:underline group-focus-visible/title:underline underline-offset-4 truncate text-sm font-semibold text-gray-100" :title="displayInfo.title">{{ displayInfo.title }}</h3>
      <CardDetails :duration="mediaFile.duration" :score="mediaFile.tmdb_score">
        <span v-if="series && mediaFile.season_number != null">{{ t("items.episodeNumber", { season: mediaFile.season_number, episode: mediaFile.episode_number ?? "?" }) }}</span>
        <span v-else-if="series">{{ t("items.episodeLabel", { episode: mediaFile.episode_number ?? "?" }) }}</span>
        <span v-else-if="displayInfo.year">{{ displayInfo.year }}</span>
      </CardDetails>
  </RouterLink>
    <AssociationWarning v-if="needsAssociation && mediaFile.item_id" :key="mediaFile.item_id" :item-id="mediaFile.item_id" :duration-seconds="mediaFile.duration" @changed="emit('changed')" />
  </article>
</template>
