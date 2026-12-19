<script setup lang="ts">
import { onMounted, onUnmounted, ref } from "vue";
import { recovery } from "@/api/client";
import { generatePassword } from "@/services/passwords";
import CopyCredentials from "./auth/CopyCredentials.vue";
import ModalDialog from "./ModalDialog.vue";

type Inbox = Awaited<ReturnType<typeof recovery.inbox>>;
type Notice = Inbox["requests"][number];
const inbox = ref<Inbox>();
const open = ref(false);
const busy = ref(false);
const failed = ref(false);
const selected = ref<Notice>();
const temporary = ref("");
let timer: number;
let revision = 0;

async function refresh() {
  const current = ++revision;
  try {
    const result = await recovery.inbox();
    if (revision === current) {
      inbox.value = result;
      failed.value = false;
    }
  } catch {
    if (revision === current) failed.value = true;
  }
}
function close() {
  open.value = false;
  temporary.value = "";
  selected.value = undefined;
}
async function resolve(notice: Notice, reset: boolean) {
  if (busy.value) return;
  busy.value = true;
  revision++;
  try {
    const password = reset ? generatePassword() : undefined;
    await recovery.resolve(notice.id, password);
    temporary.value = password ?? "";
    if (!reset) selected.value = undefined;
    await refresh();
  } catch {
    selected.value = undefined;
    failed.value = true;
  } finally {
    busy.value = false;
  }
}
onMounted(() => {
  void refresh();
  timer = window.setInterval(() => {
    if (!document.hidden && !busy.value && !selected.value) void refresh();
  }, 30000);
});
onUnmounted(() => window.clearInterval(timer));
</script>

<template>
  <button type="button" class="relative grid size-9 shrink-0 place-items-center rounded-full text-muted hover:text-white" :aria-label="$t('recovery.inbox')" :title="$t('recovery.inbox')" @click="open = true; refresh()">
    <svg aria-hidden="true" class="size-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round">
      <path d="M5 10a7 7 0 1 1 14 0c0 4 2 5 2 7H3c0-2 2-3 2-7ZM10 20q2 3 4 0" />
    </svg>
    <span v-if="inbox?.requests.length" class="absolute -right-1 -top-1 min-w-5 rounded-full bg-primary-600 px-1 text-xs leading-5 text-white">{{ inbox.requests.length }}</span>
  </button>
  <ModalDialog v-if="open" :label="$t('recovery.inbox')" :busy="busy" width="sm" @close="close">
    <div v-if="selected" class="space-y-4">
      <h3 class="break-words font-semibold">{{ $t('recovery.request', { name: selected.username }) }}</h3>
      <template v-if="temporary">
        <p>{{ $t('recovery.share') }}</p>
        <code class="block select-all rounded-lg bg-background p-3 text-center">{{ temporary }}</code>
        <div class="flex flex-wrap gap-3 text-sm"><CopyCredentials :username="selected.username" :password="temporary" /></div>
      </template>
      <template v-else>
        <p>{{ $t('recovery.verify') }}</p>
        <button type="button" class="button-primary" :disabled="busy" @click="resolve(selected, true)">{{ $t('recovery.confirm') }}</button>
      </template>
    </div>
    <div v-else class="space-y-4">
      <p v-if="failed" role="alert" class="form-error">{{ $t('recovery.error') }}</p>
      <p v-else-if="!inbox">{{ $t('common.loading') }}</p>
      <p v-else-if="!inbox.requests.length" class="text-muted">{{ $t('recovery.empty') }}</p>
      <article v-for="item in inbox?.requests" :key="item.id" class="space-y-3 rounded-xl border border-outline p-4">
        <h3 class="break-words font-semibold">{{ $t('recovery.request', { name: item.username }) }}</h3>
        <time :datetime="item.requested_at" class="text-sm text-muted">{{ new Date(item.requested_at).toLocaleString($i18n.locale) }}</time>
        <div class="flex flex-wrap gap-2">
          <RouterLink v-if="item.own_account" to="/settings" class="button-primary" @click="close">{{ $t('auth.changePassword') }}</RouterLink>
          <button v-else type="button" class="button-primary" :disabled="busy" @click="selected = item">{{ $t('recovery.reset') }}</button>
          <button type="button" class="button-secondary" :disabled="busy" @click="resolve(item, false)">{{ $t('recovery.ignore') }}</button>
        </div>
      </article>
      <RouterLink v-if="inbox?.unraid" class="text-sm text-primary-300 hover:underline" to="/dashboard/settings#unraid" @click="close">{{ $t('recovery.unraid') }}</RouterLink>
    </div>
  </ModalDialog>
</template>
