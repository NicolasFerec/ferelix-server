<script setup lang="ts">
import { computed, onUnmounted, ref } from "vue";
import { useI18n } from "vue-i18n";
import { useRoute } from "vue-router";
import type { ItemCard } from "@/api/client";
import WatchStateMenu from "./WatchStateMenu.vue";

const props = defineProps<{ season: ItemCard; selected: boolean }>();
defineEmits<{ changed: [] }>();
const { t } = useI18n();
const route = useRoute();
const label = computed(() => props.season.title || t("items.seasonNumber", { number: props.season.season_number }));
const actions = ref<InstanceType<typeof WatchStateMenu>>();
let timer: ReturnType<typeof setTimeout> | undefined;
let origin = { x: 0, y: 0 };
let held = false;
function cancel() {
  clearTimeout(timer);
  timer = undefined;
}
function showMenu() {
  cancel();
  held = true;
  actions.value?.openMenu();
}
function begin(event: PointerEvent) {
  cancel();
  held = false;
  if (event.button !== 0 || !event.isPrimary || props.season.remote) return;
  origin = { x: event.clientX, y: event.clientY };
  timer = setTimeout(showMenu, 500);
}
function move(event: PointerEvent) {
  if (Math.hypot(event.clientX - origin.x, event.clientY - origin.y) > 10) cancel();
}
function click(event: MouseEvent) {
  if (held && event.detail !== 0) {
    event.preventDefault();
    event.stopImmediatePropagation();
  }
  held = false;
}
function context(event: MouseEvent) {
  if (props.season.remote) return;
  event.preventDefault();
  showMenu();
}
onUnmounted(cancel);
</script>

<template>
  <div class="flex items-center rounded-sm" :class="selected ? 'bg-white/10 text-white' : 'text-muted hover:text-white'">
    <RouterLink :to="{query:{...route.query,season:String(season.id),page:undefined}}"
      class="select-none rounded-sm py-2 pl-3 pr-1 text-sm [-webkit-touch-callout:none]"
      :aria-current="selected ? 'page' : undefined" :draggable="false"
      @pointerdown="begin" @pointermove="move" @pointerup="cancel" @pointercancel="cancel" @pointerleave="cancel"
      @contextmenu="context" @click.capture="click" @keydown.shift.f10.prevent="showMenu">
      {{ label }}
    </RouterLink>
    <WatchStateMenu v-if="!season.remote" ref="actions" :season-label="label" :item-id="season.id"
      kind="season" :watched="season.watched" :state-revision="season.state_revision" @changed="$emit('changed')" />
  </div>
</template>
