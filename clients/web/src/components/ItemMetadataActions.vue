<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, useId } from "vue";
import { useI18n } from "vue-i18n";
import { type ItemCard, metadata } from "@/api/client";
import ModalDialog from "@/components/ModalDialog.vue";
import { useFloatingDropdown } from "@/composables/useFloatingDropdown";

const props = defineProps<{ item: Pick<ItemCard, "id" | "kind" | "title" | "season_number" | "episode_number"> }>();
const emit = defineEmits<{ associate: []; queued: [] }>();
const { t } = useI18n();
const menuId = useId();
const lifetime = new AbortController();
const { isOpen, triggerRef, menuRef, menuStyle, toggle, close } = useFloatingDropdown();
const confirming = ref(false);
const recursive = ref(true);
const pending = ref(false);
const feedback = ref("");
const failed = ref(false);
const container = computed(() => ["series", "season", "collection"].includes(props.item.kind));
const unresolvedEpisode = computed(() => props.item.kind === "episode" &&
  (props.item.season_number == null || props.item.episode_number == null));
const canAssociate = computed(() => ["movie", "series"].includes(props.item.kind) || unresolvedEpisode.value);

function dismissMenu() {
  close();
  triggerRef.value?.focus({ preventScroll: true });
}

async function toggleMenu() {
  toggle();
  if (isOpen.value) {
    await nextTick();
    menuRef.value?.querySelector<HTMLButtonElement>("button:not(:disabled)")?.focus({ preventScroll: true });
  }
}

function onMenuFocusOut(event: FocusEvent) {
  if (event.relatedTarget instanceof Node && !menuRef.value?.contains(event.relatedTarget) && event.relatedTarget !== triggerRef.value) close();
}

function openAssociation() {
  dismissMenu();
  emit("associate");
}

function startRefresh() {
  dismissMenu();
  if (container.value) {
    recursive.value = true;
    confirming.value = true;
  } else {
    void refresh(false);
  }
}

async function refresh(includeChildren: boolean) {
  if (pending.value) return;
  pending.value = true;
  feedback.value = "";
  failed.value = false;
  try {
    const current = await metadata.get(props.item.id, lifetime.signal);
    await metadata.refresh(current.id, current.revision, "unlocked", includeChildren);
    if (lifetime.signal.aborted) return;
    confirming.value = false;
    feedback.value = t("metadata.queued");
    emit("queued");
  } catch (error) {
    if (lifetime.signal.aborted) return;
    failed.value = true;
    feedback.value = error && typeof error === "object" && "status" in error && error.status === 409
      ? t("metadata.conflict")
      : error instanceof Error ? error.message : t("metadata.failed");
  } finally {
    pending.value = false;
  }
}

onUnmounted(() => lifetime.abort());
</script>

<template>
  <div class="relative">
    <button ref="triggerRef" type="button" class="button-icon" :aria-label="$t('metadata.actions')" :title="$t('metadata.actions')" :aria-controls="isOpen ? menuId : undefined" :aria-expanded="isOpen" :disabled="pending" @click="toggleMenu" @keydown.down.prevent="!isOpen && toggleMenu()">
      <svg aria-hidden="true" class="size-5" viewBox="0 0 24 24" fill="currentColor"><circle cx="5" cy="12" r="2" /><circle cx="12" cy="12" r="2" /><circle cx="19" cy="12" r="2" /></svg>
    </button>
    <Teleport to="body">
      <div v-if="isOpen" :id="menuId" ref="menuRef" :style="menuStyle" class="fixed z-[70] w-64 overflow-auto rounded-sm border border-outline bg-surface p-1 shadow-xl" @keydown.esc.stop.prevent="dismissMenu" @focusout="onMenuFocusOut">
        <button type="button" class="block w-full rounded-sm px-3 py-2.5 text-left text-sm hover:bg-white/5 focus-visible:bg-white/5 disabled:opacity-50" :disabled="unresolvedEpisode" @click="startRefresh">{{ $t('metadata.refresh') }}</button>
        <button v-if="canAssociate" type="button" class="block w-full rounded-sm px-3 py-2.5 text-left text-sm hover:bg-white/5 focus-visible:bg-white/5" @click="openAssociation">{{ $t('metadata.correctAssociation') }}</button>
      </div>
    </Teleport>
    <p v-if="feedback && !confirming" :role="failed ? 'alert' : 'status'" class="absolute top-full z-10 mt-2 w-64 rounded-sm border border-outline bg-surface p-3 text-xs shadow-lg" :class="failed ? 'text-red-200' : 'text-foreground'">{{ feedback }}</p>
    <ModalDialog v-if="confirming" :label="$t('metadata.refresh')" width="sm" :busy="pending" @close="confirming=false">
      <fieldset :disabled="pending" class="space-y-3">
        <legend class="mb-3 text-sm text-muted">{{ $t('metadata.refreshScope', { title: item.title }) }}</legend>
        <label class="flex items-center gap-3 text-sm"><input v-model="recursive" type="radio" :value="true" name="metadata-recursive" class="accent-primary-500" />{{ $t('metadata.refreshWithChildren') }}</label>
        <label class="flex items-center gap-3 text-sm"><input v-model="recursive" type="radio" :value="false" name="metadata-recursive" class="accent-primary-500" />{{ $t('metadata.refreshOnlyItem') }}</label>
      </fieldset>
      <p v-if="failed" role="alert" class="form-error mt-4">{{ feedback }}</p>
      <template #footer>
        <button type="button" class="button-secondary" :disabled="pending" @click="confirming=false">{{ $t('common.cancel') }}</button>
        <button type="button" class="button-primary" :disabled="pending" @click="refresh(recursive)">{{ $t('metadata.refresh') }}</button>
      </template>
    </ModalDialog>
  </div>
</template>
