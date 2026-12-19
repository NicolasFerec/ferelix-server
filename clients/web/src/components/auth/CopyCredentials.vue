<script setup lang="ts">
import { ref, watch } from "vue";

const props = defineProps<{ password: string; username?: string }>();
const feedback = ref("");
watch(() => [props.password, props.username], () => { feedback.value = ""; });
const fallback = ref<HTMLTextAreaElement>();
async function copy(all: boolean) {
  const value = all ? [location.origin, props.username?.trim(), props.password].join("\n") : props.password;
  try {
    await navigator.clipboard.writeText(value);
    feedback.value = "recovery.copied";
  } catch {
    feedback.value = "recovery.manual";
    // LAN HTTP may lack Clipboard API access. Keep the selection inside the active dialog.
    const input = fallback.value;
    if (!input) return;
    const active = document.activeElement;
    try {
      input.value = value;
      input.select();
      if (document.execCommand?.("copy")) feedback.value = "recovery.copied";
    } catch {
      // The visible controls also support manual copying.
    } finally {
      input.value = "";
      if (active instanceof HTMLElement) active.focus();
    }
  }
}
</script>

<template>
  <textarea ref="fallback" readonly tabindex="-1" aria-hidden="true" class="sr-only"></textarea>
  <button type="button" class="text-primary-300 hover:underline" @click="copy(false)">{{ $t('recovery.copy') }}</button>
  <button v-if="username?.trim()" type="button" class="text-primary-300 hover:underline" @click="copy(true)">{{ $t('recovery.details') }}</button>
  <span v-if="feedback" role="status">{{ $t(feedback) }}</span>
</template>
