<script setup lang="ts">
import { nextTick, onMounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import { useRoute, useRouter } from "vue-router";
import { unraid } from "@/api/client";
import { authorizationLink, beginAuthorization, finishAuthorization, supportsReturn } from "@/services/unraid";

const { t } = useI18n();
const route = useRoute();
const router = useRouter();
const status = ref<Awaited<ReturnType<typeof unraid.status>>>();
const busy = ref(false);
const message = ref("");
const nas = ref("");
const canReturn = supportsReturn(location.origin);
const manual = ref(false);
const host = /^[a-z0-9._-]+$/i.test(location.hostname) ? location.hostname : "tower.local";
const tunnel = `ssh -N -L 18659:127.0.0.1:${location.port || "8659"} root@${host}`;
const panel = ref<HTMLElement>();

watch(() => route?.hash, hash => {
  if (hash === "#unraid") panel.value?.scrollIntoView?.({ block: "center" });
});

onMounted(async () => {
  const returning = route?.query.unraid === "return";
  try {
    status.value = await unraid.status();
    if (!status.value.detected) return;
    nas.value = status.value.nas;
    if (returning) {
      busy.value = true;
      await router.replace({ path: "/dashboard/settings", hash: "#unraid" });
      const code = await finishAuthorization();
      message.value = code === 204 ? "connected" : code === 403 ? "denied" : code === 502 ? "failed" : "expired";
      status.value = await unraid.status();
      nas.value = status.value.nas;
    }
  } catch {
    message.value = returning ? "expired" : "failed";
  } finally {
    busy.value = false;
    await nextTick();
    if (route?.hash === "#unraid") panel.value?.scrollIntoView?.({ block: "center" });
  }
});

async function authorize() {
  if (busy.value) return;
  busy.value = true;
  message.value = "";
  try {
    const address = nas.value.trim();
    if (!canReturn) {
      window.open(authorizationLink(address, location.origin), "_blank", "noopener,noreferrer");
      return;
    }
    location.assign(await beginAuthorization(address));
  } catch {
    message.value = "invalid";
  } finally {
    busy.value = false;
  }
}

async function disconnect() {
  if (busy.value || !confirm(t("unraid.confirm"))) return;
  busy.value = true;
  try {
    await unraid.disconnect();
    status.value = await unraid.status();
    message.value = "removed";
  } catch {
    message.value = "failed";
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <section v-if="status?.detected || (!status && route?.hash === '#unraid' && message)" id="unraid" ref="panel" class="surface-panel scroll-mt-24 space-y-4 p-5 sm:p-6">
    <h3 class="text-lg font-semibold">{{ t('unraid.title') }}</h3>
    <p v-if="message" role="status" class="text-sm" :class="['connected','removed'].includes(message) ? 'text-emerald-300' : 'text-amber-300'">{{ t(`unraid.${message}`) }}</p>
    <p v-if="status?.managed" class="text-sm text-muted">{{ t('unraid.managed') }}</p>
    <template v-else-if="status">
      <div v-if="status.connected" class="flex flex-wrap items-center justify-between gap-3">
        <span class="break-all text-sm text-emerald-300">{{ t('unraid.active', { nas: status.nas }) }}</span>
        <button type="button" class="button-secondary" :disabled="busy" @click="disconnect">{{ t('unraid.disconnect') }}</button>
      </div>
      <template v-else>
        <p class="text-sm text-muted">{{ t('unraid.help') }}</p>
        <div v-if="!canReturn" class="space-y-3 rounded-lg bg-background p-4 text-sm">
          <p>{{ t('unraid.http') }}</p>
          <p class="text-muted">{{ t('unraid.ssh') }}</p>
          <code class="block select-all break-all text-primary-300">{{ tunnel }}</code>
          <a class="text-primary-300 underline" href="http://localhost:18659/dashboard/settings#unraid" target="_blank" rel="noopener noreferrer">{{ t('unraid.local') }}</a>
        </div>
        <div>
          <button type="button" v-if="!canReturn" :aria-expanded="manual" @click="manual = !manual" class="cursor-pointer text-sm text-primary-300">{{ t('unraid.manual') }}</button>
          <form v-if="manual || canReturn" class="mt-3 space-y-3" @submit.prevent="authorize">
            <label for="nas-url" class="field-label">{{ t('unraid.address') }}</label>
            <input id="nas-url" v-model="nas" class="field-input" type="url" required placeholder="https://nas.example.org" autocomplete="off" :disabled="busy" />
            <p v-if="!canReturn" class="text-sm text-muted">{{ t('unraid.console') }}</p>
            <code v-if="!canReturn" class="block select-all break-all text-sm">docker exec -it --user ferelix Ferelix /app/.venv/bin/python -m app.services.unraid</code>
            <button type="submit" class="button-primary" :disabled="busy">{{ t(canReturn ? 'unraid.authorize' : 'unraid.generate') }}</button>
          </form>
        </div>
      </template>
    </template>
  </section>
</template>
