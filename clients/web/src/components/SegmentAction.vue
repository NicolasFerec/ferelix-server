<script setup lang="ts">
import { ref } from "vue";
import { useI18n } from "vue-i18n";
import { segmentsApi } from "@/api/client";
import { useToast } from "@/composables/useToast";

const props = defineProps<{ itemId: number; movie?: boolean }>();
const emit = defineEmits<{ dismiss: [] }>();
const pending = ref(false);
const toast = useToast();
const { t } = useI18n();

async function analyze() {
  if (pending.value) return;
  pending.value = true;
  try {
    const counts = await segmentsApi.analyze(props.itemId);
    toast.success(t("items.analysisQueued", counts));
    emit("dismiss");
  } catch (error) {
    toast.error(t(error && typeof error === "object" && "status" in error && error.status === 409
      ? "items.analysisUnavailable" : "segments.failure"));
  } finally {
    pending.value = false;
  }
}
</script>

<template>
  <button type="button" class="block w-full rounded-sm px-3 py-2.5 text-left text-sm hover:bg-white/5 focus-visible:bg-white/5 disabled:opacity-50"
    :disabled="pending" :aria-busy="pending" @click="analyze">
    {{ $t(movie ? "items.analyzeMovie" : "items.analyzeSeries") }}
  </button>
</template>
