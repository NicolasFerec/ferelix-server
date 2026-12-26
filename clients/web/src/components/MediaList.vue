<script setup lang="ts">
import { computed, watch } from "vue";
import { useRoute } from "vue-router";
import type { ItemCard as Card, MediaCardInfo } from "@/api/client";
import { useMediaSelection } from "@/composables/useMediaSelection";
import ItemCard from "./ItemCard.vue";
import MediaCard from "./MediaCard.vue";
import SelectionActions from "./SelectionActions.vue";

const props = defineProps<{
  items: Array<MediaCardInfo | Card>;
  selectionItems?: { id: number; watched: boolean }[];
  horizontal?: boolean;
  showKind?: boolean;
  seasonContext?: boolean;
  reported?: number[];
  resumeRow?: boolean;
  sourceLibraryId?: number | string | null;
}>();
const emit = defineEmits<{ changed: []; opened: []; selecting: [active: boolean] }>();
const route = useRoute();
const entries = computed(() => props.items.map(item => ({
  item,
  portrait: route?.name === "home" || !!item.series_preview,
  id: "file_name" in item ? item.item_id : item.remote || item.remote_movie_id ? null : item.id,
  watched: "file_name" in item ? item.watched ?? item.user_view?.watched ?? false : item.watched,
  title: "file_name" in item ? item.title || item.file_name : item.title,
})));
const selectable = computed(() => props.selectionItems ?? entries.value);
const ids = computed(() => [...new Set(selectable.value.flatMap(entry => entry.id ? [entry.id] : []))]);
const { selected, displayed, active, busy, choose, selectAll, clear, hover } = useMediaSelection(ids);
watch(active, value => emit("selecting", value));
const selection = computed(() => selectable.value.filter(entry => entry.id && selected.value.has(entry.id)));
const hasWatched = computed(() => selection.value.some(entry => entry.watched));
const hasUnwatched = computed(() => selection.value.some(entry => !entry.watched));
watch(() => route?.fullPath, clear);
</script>

<template>
  <div v-for="({ item, id, title, portrait }, index) in entries" :key="('file_name' in item ? 'file:' : 'item:') + item.id" class="group/select relative min-w-0"
    :class="{ 'poster-tile': horizontal, 'select-none': active }">
    <span v-if="id && reported?.includes(id)" class="pointer-events-none absolute right-2 top-2 z-10 rounded bg-black/80 px-2 text-amber-300" :title="$t('community.known')">⚠</span>
    <div :inert="active && !!id" :class="{ 'opacity-70': id && active && !displayed.has(id) }">
      <slot v-if="!('file_name' in item)" name="editorial" :item="item" :index="index">
      <ItemCard :portrait="portrait" :resume-row="resumeRow" @opened="emit('opened')" :item="item" :return-to="route?.fullPath" :show-kind="showKind" :season-context="seasonContext"
        @changed="emit('changed')">
        <template #poster><slot name="poster" :item="item" /></template>
      </ItemCard>
      </slot>
      <MediaCard v-else :portrait="portrait" :media-file="item" :source-library-id="sourceLibraryId" :return-to="route?.fullPath"
        @changed="emit('changed')" />
      <slot name="caption" :item="item" :index="index" />
    </div>
    <button v-if="id" type="button" class="absolute left-0 top-0 z-10 rounded-sm cursor-pointer focus-visible:outline-2 focus-visible:outline-primary-300"
      :class="active ? 'size-full' : 'poster-select group-has-[.poster-banner]/select:top-8 size-8 opacity-0 motion-safe:transition-opacity group-has-[.poster-surface:hover]/select:opacity-100 hover:opacity-100 focus-visible:opacity-100 [@media(hover:none)]:opacity-100'"
      :aria-label="$t('selection.select', { title })" :aria-pressed="selected.has(id)" :disabled="busy"
      @mouseenter="hover(id, $event)" @mouseleave="hover(undefined, $event)"
      @click.stop="choose(id, $event)">
      <span v-if="displayed.has(id)" class="absolute inset-x-0 top-0 rounded-sm ring-2 ring-inset ring-primary-400 data-preview:bg-primary-500/20"
        :data-preview="!selected.has(id) || undefined"
        :class="!portrait && ('file_name' in item ? item.item_kind : item.kind) === 'episode' ? 'aspect-video' : 'aspect-2/3'" />
      <span class="absolute left-2 top-2 grid size-3.5 place-items-center rounded-full border-[1.5px] shadow-md"
        :class="[active && 'group-has-[.poster-banner]/select:top-10', displayed.has(id) ? 'border-primary-400 bg-primary-600 text-white' : 'border-white/80 bg-black/50 hover:border-white']">
        <svg v-if="displayed.has(id)" aria-hidden="true" class="size-2.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3"><path d="m5 12 4 4L19 6"/></svg>
      </span>
    </button>
  </div>
  <SelectionActions v-if="active" v-model:busy="busy" :ids="[...selected]" :loaded-only="!!selectionItems" :all-selected="selected.size===ids.length"
    :has-watched="hasWatched" :has-unwatched="hasUnwatched"
    @all="selectAll" @clear="clear" @changed="emit('changed')" @skipped="selected = new Set($event)" />
</template>
