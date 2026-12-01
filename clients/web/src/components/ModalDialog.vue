<script setup lang="ts">
import { onBeforeUnmount, onMounted, onUnmounted, useId, useTemplateRef } from "vue";

const props = defineProps<{ label: string; width?: "sm" | "md" | "lg"; busy?: boolean }>();
const emit = defineEmits<{ close: [] }>();
const headingId = useId();
const dialog = useTemplateRef<HTMLDialogElement>("dialog");
const returnFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
const widths = { sm: "max-w-md", md: "max-w-2xl", lg: "max-w-4xl" };

function close() {
  if (!props.busy) emit("close");
}

onMounted(() => dialog.value?.showModal());
onBeforeUnmount(() => dialog.value?.close());
onUnmounted(() => {
  if (returnFocus?.isConnected) returnFocus.focus({ preventScroll: true });
});
</script>

<template>
  <dialog ref="dialog" :aria-labelledby="headingId" class="modal-dialog fixed inset-0 m-0 h-full max-h-none w-full max-w-none items-center justify-center overflow-hidden bg-black/70 p-4 text-foreground open:flex" @click.self="close" @keydown.esc.stop.prevent="close" @cancel.prevent="close">
    <section class="surface-panel flex max-h-full min-h-0 w-full flex-col overflow-hidden" :class="widths[width ?? 'md']">
      <header class="flex shrink-0 items-center justify-between gap-4 border-b border-outline px-5 py-3 sm:px-6">
        <h2 :id="headingId" class="min-w-0 text-lg font-semibold">{{ label }}</h2>
        <button type="button" class="button-icon shrink-0" :aria-label="$t('common.close')" :title="$t('common.close')" :disabled="busy" @click="close">
          <svg aria-hidden="true" class="size-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="m6 6 12 12M18 6 6 18" /></svg>
        </button>
      </header>
      <div class="min-h-0 overflow-y-auto overscroll-contain px-5 py-5 sm:px-6">
        <slot />
      </div>
      <footer v-if="$slots.footer" class="flex shrink-0 flex-wrap items-center justify-end gap-2 border-t border-outline px-5 py-3 sm:px-6">
        <slot name="footer" />
      </footer>
    </section>
  </dialog>
</template>
