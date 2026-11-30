<script setup lang="ts">
import { computed } from "vue";
import { useI18n } from "vue-i18n";

const props = defineProps<{ label: string; locked: boolean; automatic?: boolean }>();
defineEmits<{ toggle: [] }>();
const { t } = useI18n();
const hint = computed(() => t(
  props.automatic ? "metadata.lockedByEdit" : props.locked ? "metadata.unlockField" : "metadata.lockField",
  { field: props.label },
));
</script>

<template>
  <button
    type="button"
    :aria-label="hint"
    :title="!locked ? t('metadata.autoLockHint') : hint"
    :aria-pressed="locked"
    :disabled="automatic"
    class="flex w-11 shrink-0 items-center justify-center self-stretch rounded-l-xl border border-r-0 border-outline focus-visible:z-10 focus-visible:outline-2 focus-visible:outline-primary-400"
    :class="locked ? 'bg-primary-400/20 text-primary-200' : 'bg-surface-raised text-muted hover:text-white'"
    @click="$emit('toggle')"
  >
    <svg aria-hidden="true" class="size-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <rect x="5" y="11" width="14" height="10" rx="2" />
      <path :d="locked ? 'M8 11V7a4 4 0 0 1 8 0v4' : 'M8 11V7a4 4 0 0 1 7.7-1.5'" />
      <path d="M12 15v2" />
    </svg>
  </button>
</template>
