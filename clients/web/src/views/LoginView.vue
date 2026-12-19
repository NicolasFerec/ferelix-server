<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useI18n } from "vue-i18n";
import { useRoute, useRouter } from "vue-router";
import { auth, recovery } from "@/api/client";
import AuthLayout from "@/components/auth/AuthLayout.vue";
import PasswordField from "@/components/auth/PasswordField.vue";
import QrLogin from "@/components/auth/QrLogin.vue";
import { useUser } from "@/composables/useUser";
import {accounts} from "@/services/accounts";
import { safeReturnTo } from "@/services/authNavigation";

const { t, locale } = useI18n();
const { updateUser } = useUser();
const router = useRouter();
const route = useRoute();
const qr=ref(false);
const mode = ref<"login" | "forgot" | "sent" | "change">("login");
const replacement = ref("");
const confirmation = ref("");
function reset(next: "login" | "forgot") {
  mode.value = next;
  error.value = password.value = replacement.value = confirmation.value = "";
}
const username = ref("");
const password = ref("");
const loading = ref(false);
const error = ref("");
const notice = computed(() => route.query.reason === "expired" ? t("auth.sessionExpired") : route.query.reason === "password-changed" ? t("auth.passwordChanged") : "");

onMounted(async () => {
  try {
    const status = await auth.checkSetupStatus();
    if (status && !status.setup_complete) await router.replace("/setup");
  } catch { /* A temporary status failure must not prevent login. */ }
});

async function handleLogin() {
  if (loading.value) return;
  error.value = "";
  loading.value = true;
  try {
    if (mode.value === "forgot") {
      await recovery.request(username.value.trim());
      mode.value = "sent";
      return;
    }
    if (mode.value === "change") {
      if (replacement.value !== confirmation.value) { error.value = t("settings.passwordMismatch"); return; }
      if (replacement.value === password.value) { error.value = t("recovery.different"); return; }
    }
    const switching=accounts().length>0;
    await auth.login(username.value.trim(), password.value, undefined, replacement.value || undefined);
    if(switching){location.replace(safeReturnTo(route.query.redirect));return;}
    const user = await auth.getCurrentUser();
    updateUser(user);
    if (user.language) locale.value = user.language;
    await router.replace(safeReturnTo(route.query.redirect));
  } catch (cause) {
    const status = cause && typeof cause === "object" && "status" in cause ? cause.status : undefined;
    if (status === 428) { mode.value = "change"; return; }
    if (mode.value === "change" && (status === 401 || status === 409)) reset("login");
    error.value = t(status === 401 || status === 403 ? "login.failed" : "auth.unavailable");
    if (status === 401 || status === 403) document.getElementById("username")?.focus();
  } finally {
    loading.value = false;
  }
}
</script>

<template>
  <AuthLayout :title="$t('login.title')" :subtitle="$t('auth.accountHelp')">
    <p v-if="notice" role="status" class="mb-6 rounded-xl border border-primary-400/20 bg-primary-500/10 p-4 text-sm leading-6 text-primary-200">{{ notice }}</p>
    <p class="mb-5 text-sm text-muted">{{ $t('accounts.warning') }}</p>
    <QrLogin v-if="qr" :destination="safeReturnTo(route.query.redirect)" />
    <p v-else-if="mode === 'sent'" role="status">{{ $t('recovery.sent') }}</p>
    <form v-else class="space-y-6" :aria-busy="loading" @submit.prevent="handleLogin">
      <p v-if="error" role="alert" class="form-error">{{ error }}</p>
      <div class="space-y-2">
        <label for="username" class="field-label">{{ $t('login.username') }}</label>
        <input id="username" :readonly="mode === 'change'" maxlength="255" v-model="username" name="username" type="text" autocomplete="username" autocapitalize="none" :spellcheck="false" required class="field-input" />
      </div>
      <template v-if="mode === 'change'">
        <p>{{ $t('recovery.choose') }}</p>
        <PasswordField id="replacement" v-model="replacement" :label="$t('settings.password')" autocomplete="new-password" generate-option required @generated="confirmation = $event" />
        <PasswordField id="confirmation" v-model="confirmation" :label="$t('settings.confirmPassword')" autocomplete="new-password" required />
      </template>
      <PasswordField v-if="mode === 'login'" id="password" v-model="password" :label="$t('login.password')" autocomplete="current-password" required />
      <button type="submit" :disabled="loading" class="button-primary w-full">
        <span v-if="loading" class="size-4 animate-spin rounded-full border-2 border-white/30 border-t-white" aria-hidden="true"></span>
        {{ $t(mode === 'forgot' ? 'recovery.send' : mode === 'change' ? 'auth.changePassword' : loading ? 'login.signingIn' : 'login.signIn') }}
      </button>
    </form>
    <button v-if="!qr" type="button" class="mt-4 w-full text-sm text-primary-300" :disabled="loading" @click="reset(mode === 'login' ? 'forgot' : 'login')">{{ $t(mode === 'login' ? 'recovery.forgot' : 'login.signIn') }}</button>
    <button v-if="mode === 'login'" type="button" class="button-secondary mt-4 w-full" :disabled="loading" @click="qr=!qr">{{ $t(qr ? 'login.password' : 'accounts.qr') }}</button>
    <RouterLink v-if="accounts().length" class="mt-5 block text-center text-primary-300" to="/accounts">{{ $t('accounts.switch') }}</RouterLink>
  </AuthLayout>
</template>
