<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useI18n } from "vue-i18n";
import { type SegmentAction, type SegmentStatus, segmentsApi } from "@/api/client";
import { useToast } from "@/composables/useToast";
import AdminIcon from "./AdminIcon.vue";

const props = defineProps<{ kind: "intro" | "credits"; status?: SegmentStatus["tasks"][string]; playing?: boolean }>();
const emit = defineEmits<{ refresh: [] }>();
const { t, n } = useI18n();
const toast = useToast();
const busy = ref(false);
const card = ref<HTMLElement>();
const title = computed(() => t(props.kind === "intro" ? "activity.segment_intro" : "activity.segment_credits"));
const processed = computed(() => (props.status?.done ?? 0) + (props.status?.errors ?? 0));
const state = computed(() => {
    const status = props.status;
    if (!status?.enabled) return t("segments.off");
    if (status.paused && !status.manual_pending) return t("segments.paused");
    if (props.playing && status.pending) return t("segments.playing");
    if (status.devices.length) return [t("jobs.status.running"), ...status.devices].join(" · ");
    return status.pending ? t("jobs.status.pending") : t("segments.idle");
});

onMounted(() => {
    if (props.kind === "intro" && window.location.hash === "#segments") card.value?.scrollIntoView?.({ block: "center" });
});

async function control(action: SegmentAction) {
    if (busy.value || (action === "rescan" && !window.confirm(t("segments.confirm", { task: title.value })))) return;
    busy.value = true;
    try {
        await segmentsApi.control(action, props.kind);
        toast.success(t("segments.accepted"));
        emit("refresh");
    } catch {
        toast.error(t("segments.failure"));
    } finally {
        busy.value = false;
    }
}
</script>

<template>
    <article :id="kind === 'intro' ? 'segments' : 'segment-credits'" ref="card" class="flex min-w-0 flex-col rounded-xl border border-outline bg-surface p-4">
        <div class="mb-3 flex items-start justify-between gap-3">
            <h4 class="flex items-start gap-2.5 text-base font-semibold leading-5 text-white">
                <AdminIcon name="segments" class="size-5 shrink-0 text-primary-300" />
                {{ title }}
            </h4>
            <RouterLink to="/dashboard/segments" class="-mt-2 grid size-9 shrink-0 place-items-center text-muted hover:text-white"
                :aria-label="t('common.edit') + ' · ' + title" :title="t('common.edit')">
                <AdminIcon name="edit" class="size-4" />
            </RouterLink>
        </div>
        <button v-if="!status" type="button" class="text-sm text-red-400" @click="emit('refresh')">{{ t("segments.failure") }}</button>
        <template v-else>
            <div class="flex flex-wrap items-baseline justify-between gap-2 text-sm">
                <span class="text-primary-300">{{ state }}</span>
                <span class="tabular-nums text-muted">{{ n(processed) }} / {{ n(processed + status.pending) }}</span>
            </div>
            <progress class="my-2 h-1 w-full accent-primary-500" :aria-label="t('jobs.progress')" :value="processed" :max="processed + status.pending || 1" />
            <div class="flex flex-wrap gap-x-4 text-xs text-muted">
                <span v-for="k in (['pending','errors'] as const)" :key="k" :class="{'text-amber-400': k === 'errors' && status.errors}">
                    {{ t('segments.' + k) }} · {{ n(status[k]) }}
                </span>
            </div>
            <p v-if="status.manual_pending" class="mt-2 text-xs text-primary-300">{{ t("items.manualPending", { count: status.manual_pending }) }}</p>
            <p v-if="status.last_error" class="mt-2 wrap-anywhere text-xs text-amber-400">{{ status.last_error }}</p>
            <details class="mt-3 border-t border-outline pt-2.5 text-sm text-muted">
                <summary class="cursor-pointer hover:text-white">{{ t("segments.actions") }}</summary>
                <div class="my-3 grid gap-1">
                    <span>{{ t('segments.done') }} · {{ n(status.done) }}</span>
                    <span>{{ t('segments.found') }} · {{ n(status.found) }}</span>
                    <span v-if="status.seconds">{{ n(Math.round(status.done * 3600 / status.seconds)) }} {{ t('segments.rate') }}</span>
                </div>
                <fieldset v-if="status.enabled" class="flex flex-wrap gap-2" :disabled="busy">
                    <button class="button-secondary" type="button" @click="control(status.paused ? 'resume' : 'pause')">
                        {{ t(status.paused ? "segments.resume" : "segments.pause") }}
                    </button>
                    <button v-if="status.paused && status.manual_pending" type="button" class="button-secondary" @click="control('pause')">{{ t("items.pauseManual") }}</button>
                    <button v-for="action in (['missing','retry','rescan'] as const)" :key="action" type="button"
                        class="button-secondary whitespace-normal" :disabled="status.paused || (action === 'retry' && !status.errors)"
                        @click="control(action)">{{ t('segments.' + action) }}</button>
                </fieldset>
            </details>
        </template>
    </article>
</template>
