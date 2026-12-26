<script setup lang="ts">
import { computed, onUnmounted, ref } from "vue";
import { useI18n } from "vue-i18n";
import { type ItemCard, metadata } from "@/api/client";
import ModalDialog from "@/components/ModalDialog.vue";
import { beginMetadataRefresh } from "@/composables/useActivity";
import { associationLabel } from "@/services/association";
import SegmentAction from "./SegmentAction.vue";

export type MetadataActionItem = Pick<ItemCard, "id" | "kind" | "title" | "season_number" | "episode_number"> & { association_detached?: boolean; metadata_status?: string; provider_ids?: Record<string,string> };
const props = defineProps<{ open: boolean; item: MetadataActionItem }>();
const emit = defineEmits<{ dismiss: []; associate: []; queued: []; detached: []; failed: [message: string] }>();
const { t } = useI18n();
const lifetime = new AbortController();
const confirmingDetach = ref(false);
const detachRevision = ref<number>();
const canDetach = computed(() => ["movie", "series", "collection"].includes(props.item.kind) &&
  !!Object.values(props.item.provider_ids ?? {}).some(Boolean));
const pending = defineModel<boolean>("pending", { default: false });
const detachError = ref("");
const unresolvedEpisode = computed(() => props.item.kind === "episode" &&
  (props.item.season_number == null || props.item.episode_number == null));
const canAssociate = computed(() => ["movie", "series", "collection"].includes(props.item.kind) || unresolvedEpisode.value);

function openAssociation() {
  emit("dismiss");
  emit("associate");
}

async function startDetach() {
  emit("dismiss");
  detachRevision.value = undefined;
  detachError.value = "";
  confirmingDetach.value = true;
  pending.value = true;
  try {
    const current = await metadata.get(props.item.id, lifetime.signal);
    if (lifetime.signal.aborted) return;
    const ids = props.item.provider_ids ?? {};
    if (Object.keys(current.provider_ids).length !== Object.keys(ids).length ||
      Object.entries(ids).some(([provider, id]) => current.provider_ids[provider] !== id)) {
      detachError.value = t("metadata.conflict");
      return;
    }
    detachRevision.value = current.revision;
  } catch {
    if (!lifetime.signal.aborted) detachError.value = t("metadata.failed");
  } finally {
    pending.value = false;
  }
}

async function detach() {
  if (pending.value || detachRevision.value == null) return;
  pending.value = true;
  detachError.value = "";
  try {
    await metadata.detach(props.item.id, detachRevision.value);
    if (lifetime.signal.aborted) return;
    confirmingDetach.value = false;
    emit("detached");
  } catch (error) {
    if (lifetime.signal.aborted) return;
    if (error && typeof error === "object" && "status" in error && error.status === 409) {
      detachRevision.value = undefined;
      detachError.value = t("metadata.conflict");
    } else {
      detachError.value = t("metadata.failed");
    }
  } finally {
    pending.value = false;
  }
}

async function refresh() {
  if (pending.value) return;
  emit("dismiss");
  pending.value = true;
  const finish = beginMetadataRefresh(props.item.id);
  try {
    const current = await metadata.get(props.item.id, lifetime.signal);
    lifetime.signal.throwIfAborted();
    await metadata.refresh(current.id, current.revision, "unlocked");
    finish(true);
    if (lifetime.signal.aborted) return;
    emit("queued");
  } catch (error) {
    finish(false);
    if (lifetime.signal.aborted) return;
    emit("failed", error && typeof error === "object" && "status" in error && error.status === 409
      ? t("metadata.conflict")
      : error instanceof Error ? error.message : t("metadata.failed"));
  } finally {
    pending.value = false;
  }
}

onUnmounted(() => lifetime.abort());
</script>

<template>
  <template v-if="open">
    <button v-if="!item.association_detached && (item.kind !== 'collection' || item.provider_ids?.tmdb)" type="button" class="block w-full rounded-sm px-3 py-2.5 text-left text-sm hover:bg-white/5 focus-visible:bg-white/5 disabled:opacity-50" :disabled="unresolvedEpisode && item.episode_number == null" @click="refresh">{{ $t('metadata.refresh') }}</button>
    <SegmentAction v-if="['series','movie','season'].includes(item.kind)" :item-id="item.id" :movie="item.kind==='movie'" @dismiss="emit('dismiss')" />
    <button v-if="canAssociate" type="button" class="block w-full rounded-sm px-3 py-2.5 text-left text-sm hover:bg-white/5 focus-visible:bg-white/5" @click="openAssociation">{{ $t(associationLabel(item)) }}</button>
    <button v-if="canDetach" type="button" class="block w-full rounded-sm px-3 py-2.5 text-left text-sm text-red-300 hover:bg-white/5 focus-visible:bg-white/5" @click="startDetach">{{ $t('metadata.detach') }}</button>
  </template>
  <Teleport to="body">
    <ModalDialog v-if="confirmingDetach" :label="$t('metadata.detachTitle', { title: item.title })" width="sm" :busy="pending" @close="confirmingDetach=false">
      <p class="text-sm leading-relaxed text-muted">{{ $t("metadata.detachHint") }}</p>
      <p v-if="detachError" role="alert" class="form-error mt-4">{{ detachError }}</p>
      <template #footer>
        <button type="button" class="button-secondary" :disabled="pending" @click="confirmingDetach=false">{{ $t("common.cancel") }}</button>
        <button type="button" class="button-primary bg-red-700 hover:bg-red-600" :disabled="pending || detachRevision == null" @click="detach">{{ $t("metadata.confirmDetach") }}</button>
      </template>
    </ModalDialog>
  </Teleport>
</template>
