<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import {
    type GpuPolicy,
    type HardwareAccelerationStatus,
    type Settings,
    type SettingsUpdate,
    settings as settingsApi,
} from "@/api/client";
import { useToast } from "@/composables/useToast";
import GpuSettings from "./GpuSettings.vue";
import ImageStorage from "./ImageStorage.vue";
import ManagerSettings from "./ManagerSettings.vue";
import RemoteAccess from "./RemoteAccess.vue";
import StorageOverview from "./StorageOverview.vue";
import UnraidNotifications from "./UnraidNotifications.vue";
import WindowsUpdates from "./WindowsUpdates.vue";

const props = defineProps<{ section?: "settings" | "playback" | "transcoding"; target?: string }>();
const { t } = useI18n();
const toast = useToast();

const loading = ref(false);
const saving = ref(false);
const hardwareLoading = ref(false);
const loadError = ref("");
const saveError = ref("");
const hardwareError = ref("");

const scanInterval = ref<HTMLInputElement>();
const cleanupHour = ref<HTMLInputElement>();

// The target field mounts only once the settings request has completed.
watch(
    () => {
        if (props.target === "#library_scan_interval_minutes") return scanInterval.value;
        if (props.target === "#cleanup_schedule_hour") return cleanupHour.value;
        return undefined;
    },
    (input) => {
        if (!input) return;
        input.scrollIntoView({ block: "center" });
        input.focus({ preventScroll: true });
    },
    { flush: "post" },
);

const originalSettings = ref<Settings | null>(null);
const hardwareStatus = ref<HardwareAccelerationStatus | null>(null);
const defaultPolicy: GpuPolicy = { strategy: "balanced", devices: {} };
const policy = ref<GpuPolicy>(defaultPolicy);
const policyChanged = computed(
  () => JSON.stringify(policy.value) !== JSON.stringify(originalSettings.value?.gpu_policy ?? defaultPolicy),
);
const formData = ref({
    library_watch_enabled: true,
    scan_workers: 0,
    library_scan_interval_minutes: 120,
    cleanup_schedule_hour: 3,
    cleanup_schedule_minute: 0,
    cleanup_grace_period_days: 30,
    hardware_transcoding_device: "auto",
    watched_threshold_percent: 90,
    next_up_retention_days: 90,
});

const hasChanges = computed(() => {
    if (!originalSettings.value) return false;

    return (
        policyChanged.value ||
        formData.value.library_watch_enabled !== (originalSettings.value.library_watch_enabled ?? true) ||
        formData.value.scan_workers !== (originalSettings.value.scan_workers ?? 0) ||
        formData.value.library_scan_interval_minutes !== originalSettings.value.library_scan_interval_minutes ||
        formData.value.cleanup_schedule_hour !== originalSettings.value.cleanup_schedule_hour ||
        formData.value.cleanup_schedule_minute !== originalSettings.value.cleanup_schedule_minute ||
        formData.value.cleanup_grace_period_days !== originalSettings.value.cleanup_grace_period_days ||
        formData.value.hardware_transcoding_device !== originalSettings.value.hardware_transcoding_device ||
        formData.value.watched_threshold_percent !== originalSettings.value.watched_threshold_percent ||
        formData.value.next_up_retention_days !== originalSettings.value.next_up_retention_days
    );
});

const acceleration = computed({
  get: () => formData.value.hardware_transcoding_device !== "software",
  set(enabled: boolean) {
    formData.value.hardware_transcoding_device = enabled
      ? originalSettings.value?.hardware_transcoding_device === "software"
        ? "auto"
        : originalSettings.value?.hardware_transcoding_device ?? "auto"
      : "software";
    if (enabled && policyChanged.value) formData.value.hardware_transcoding_device = "auto";
  },
});

// Preserve the old single-device selection until the hardware settings are edited.
const displayedPolicy = computed<GpuPolicy>({
  get() {
    const selection = acceleration.value ? formData.value.hardware_transcoding_device : originalSettings.value?.hardware_transcoding_device ?? "auto";
    if (selection === "auto" || selection === "software") return policy.value;
    const paths = hardwareStatus.value?.devices ?? [];
    const pinned = paths.find(d => d.id === selection);
    const devices = { ...policy.value.devices };
    for (const device of paths) {
      const key = device.physical_id || device.id;
      const rule = devices[key] ?? { enabled: true, priority: 0, sessions: 0 };
      devices[key] = { ...rule, enabled: rule.enabled && key === (pinned?.physical_id || pinned?.id) };
    }
    return { ...policy.value, devices };
  },
  set(value) {
    policy.value = value;
    formData.value.hardware_transcoding_device = "auto";
  },
});

async function loadSettings() {
    loading.value = true;
    loadError.value = "";

    try {
        const settings = await settingsApi.getSettings();
        originalSettings.value = { ...settings };
        policy.value = settings.gpu_policy ?? defaultPolicy;
        formData.value = {
            library_watch_enabled: settings.library_watch_enabled ?? true,
            scan_workers: settings.scan_workers ?? 0,
            library_scan_interval_minutes: settings.library_scan_interval_minutes,
            cleanup_schedule_hour: settings.cleanup_schedule_hour,
            cleanup_schedule_minute: settings.cleanup_schedule_minute,
            cleanup_grace_period_days: settings.cleanup_grace_period_days,
            hardware_transcoding_device: settings.hardware_transcoding_device,
            watched_threshold_percent: settings.watched_threshold_percent,
            next_up_retention_days: settings.next_up_retention_days,
        };
    } catch (err) {
        console.error("Failed to load settings:", err);
        loadError.value = err.data?.detail || t("settings.loadError");
    } finally {
        loading.value = false;
    }
}

async function loadHardwareStatus(refresh = false) {
    hardwareLoading.value = true;
    hardwareError.value = "";

    try {
        hardwareStatus.value = await settingsApi.getHardwareTranscodingStatus(refresh);
    } catch (err) {
        console.error("Failed to load hardware transcoding status:", err);
        hardwareError.value = err.data?.detail || t("settings.hardwareTranscoding.loadError");
    } finally {
        hardwareLoading.value = false;
    }
}

async function saveSettings() {
    saving.value = true;
    saveError.value = "";

    try {
        const updateData: SettingsUpdate = {};
        if (formData.value.library_watch_enabled !== (originalSettings.value.library_watch_enabled ?? true)) {
            updateData.library_watch_enabled = formData.value.library_watch_enabled;
        }
        if (formData.value.scan_workers !== (originalSettings.value.scan_workers ?? 0)) {
            updateData.scan_workers = formData.value.scan_workers;
        }

        if (formData.value.library_scan_interval_minutes !== originalSettings.value.library_scan_interval_minutes) {
            updateData.library_scan_interval_minutes = formData.value.library_scan_interval_minutes;
        }
        if (formData.value.cleanup_schedule_hour !== originalSettings.value.cleanup_schedule_hour) {
            updateData.cleanup_schedule_hour = formData.value.cleanup_schedule_hour;
        }
        if (formData.value.cleanup_schedule_minute !== originalSettings.value.cleanup_schedule_minute) {
            updateData.cleanup_schedule_minute = formData.value.cleanup_schedule_minute;
        }
        if (formData.value.cleanup_grace_period_days !== originalSettings.value.cleanup_grace_period_days) {
            updateData.cleanup_grace_period_days = formData.value.cleanup_grace_period_days;
        }
        if (formData.value.hardware_transcoding_device !== originalSettings.value.hardware_transcoding_device) {
            updateData.hardware_transcoding_device = formData.value.hardware_transcoding_device;
        }

        if (formData.value.watched_threshold_percent !== originalSettings.value.watched_threshold_percent)
            updateData.watched_threshold_percent = formData.value.watched_threshold_percent;
        if (formData.value.next_up_retention_days !== originalSettings.value.next_up_retention_days)
            updateData.next_up_retention_days = formData.value.next_up_retention_days;
        if (policyChanged.value) updateData.gpu_policy = policy.value;
        else if (!acceleration.value && updateData.hardware_transcoding_device && displayedPolicy.value !== policy.value)
          updateData.gpu_policy = displayedPolicy.value;
        const updatedSettings = await settingsApi.updateSettings(updateData);
        originalSettings.value = { ...updatedSettings };
        policy.value = updatedSettings.gpu_policy ?? defaultPolicy;
        formData.value.hardware_transcoding_device = updatedSettings.hardware_transcoding_device;
        if (!props.section || props.section === "transcoding") await loadHardwareStatus();

        toast.success(t("settings.saveSuccess"));
    } catch (err) {
        console.error("Failed to save settings:", err);
        saveError.value = err.data?.detail || t("settings.saveError");
        toast.error(saveError.value);
    } finally {
        saving.value = false;
    }
}

onMounted(() => {
    loadSettings();
    if (!props.section || props.section === "transcoding") loadHardwareStatus();
});
</script>

<template>
    <div class="settings-panel max-w-4xl">
        <div class="flex justify-between items-center mb-6">
            <h2 class="page-heading">{{ $t(section ? "admin." + section : "settings.title") }}</h2>
        </div>

        <!-- Loading state -->
        <div v-if="loading" class="text-center text-gray-400 py-12">
            {{ $t("common.loading") }}
        </div>

        <!-- Error state -->
        <div v-else-if="loadError" class="text-center text-red-400 py-12">
            <p>{{ loadError }}</p>
            <button
                type="button"
                @click="loadSettings"
                class="mt-4 px-4 py-2 text-sm font-medium text-white bg-primary-600 hover:bg-primary-700 rounded-md"
            >
                {{ $t("common.retry") }}
            </button>
        </div>

        <!-- Settings form -->
        <div v-else class="space-y-8">
            <template v-if="!section || section === 'settings'">
                <StorageOverview>
                    <RouterLink class="text-sm font-medium text-primary-300 hover:underline" to="/dashboard/onboarding">{{ t("onboarding.reopen") }}</RouterLink>
                </StorageOverview>
                <div class="surface-panel p-5 sm:p-6">
                    <h3 class="text-xl font-semibold text-white mb-2">
                        {{ $t("settings.libraryScanner.title") }}
                    </h3>
                    <p class="text-gray-400 text-sm mb-4">
                        {{ $t("settings.libraryScanner.description") }}
                    </p>

                    <div class="setting-lines">
                        <div class="setting-line">
                            <label for="library_watch_enabled" class="field-label">
                                {{ t("libraries.watchEnabled") }}
                            </label>
                            <input
                                id="library_watch_enabled"
                                v-model="formData.library_watch_enabled"
                                type="checkbox"
                                :aria-checked="formData.library_watch_enabled" role="switch"
                                class="admin-switch"
                                aria-describedby="library-watch-hint"
                                :disabled="saving"
                            />
                            <p id="library-watch-hint" class="text-xs text-muted">
                                {{ t("settings.libraryScanner.watchHint") }}
                            </p>
                        </div>
                        <div>
                            <label for="library_scan_interval_minutes" class="field-label mb-2">
                                {{ $t("settings.libraryScanner.interval") }}
                            </label>
                            <div class="flex items-center gap-2">
                                <input
                                    ref="scanInterval"
                                    id="library_scan_interval_minutes"
                                    v-model.number="formData.library_scan_interval_minutes"
                                    type="number"
                                    min="1"
                                    class="field-input max-w-28"
                                    :disabled="saving"
                                />
                                <span class="text-gray-400 whitespace-nowrap">
                                    {{ $t("settings.libraryScanner.minutes") }}
                                </span>
                            </div>
                            <p class="mt-1 text-xs text-muted">
                                {{ $t("settings.libraryScanner.intervalHint") }}
                            </p>
                        </div>
                        <div>
                            <label for="scan-workers" class="field-label mb-2">{{
                                t("settings.libraryScanner.workers")
                            }}</label>
                            <select
                                id="scan-workers"
                                v-model.number="formData.scan_workers"
                                class="field-input"
                                :disabled="saving"
                                aria-describedby="scan-workers-hint"
                            >
                                <option :value="0">
                                    {{
                                        t("settings.libraryScanner.autoWorkers", {
                                            count: originalSettings?.automatic_scan_workers,
                                        })
                                    }}
                                </option>
                                <option v-for="n in 8" :key="n" :value="n">{{ n }}</option>
                            </select>
                            <p id="scan-workers-hint" class="mt-1 text-xs text-gray-400">
                                {{ t("settings.libraryScanner.workersHint") }}
                            </p>
                        </div>
                    </div>
                </div>

                <ImageStorage />

                <!-- Database Cleanup Settings -->
                <div class="surface-panel p-5 sm:p-6">
                    <h3 class="text-xl font-semibold text-white mb-2">
                        {{ $t("settings.cleanupJob.title") }}
                    </h3>
                    <p class="text-gray-400 text-sm mb-4">
                        {{ $t("settings.cleanupJob.description") }}
                    </p>

                    <div class="setting-lines">
                        <div>
                            <label for="cleanup_schedule_hour" class="field-label mb-2">
                                {{ $t("settings.cleanupJob.schedule") }}
                                <span class="text-muted text-xs ml-1">
                                    {{ $t("settings.cleanupJob.timeFormat") }}
                                </span>
                            </label>
                            <div class="flex items-center gap-2">
                                <input
                                    ref="cleanupHour"
                                    id="cleanup_schedule_hour"
                                    v-model.number="formData.cleanup_schedule_hour"
                                    type="number"
                                    min="0"
                                    max="23"
                                    class="field-input max-w-20"
                                    placeholder="3"
                                    :disabled="saving"
                                />
                                <span class="text-gray-400">:</span>
                                <input
                                    :aria-label="$t('settings.cleanupJob.minute')"
                                    v-model.number="formData.cleanup_schedule_minute"
                                    type="number"
                                    min="0"
                                    max="59"
                                    class="field-input max-w-20"
                                    placeholder="0"
                                    :disabled="saving"
                                />
                            </div>
                            <p class="mt-1 text-xs text-muted">
                                {{ $t("settings.cleanupJob.scheduleHint") }}
                            </p>
                        </div>

                        <div>
                            <label for="cleanup_grace_period_days" class="field-label mb-2">
                                {{ $t("settings.cleanupJob.gracePeriod") }}
                            </label>
                            <div class="flex items-center gap-2">
                                <input
                                    id="cleanup_grace_period_days"
                                    v-model.number="formData.cleanup_grace_period_days"
                                    type="number"
                                    min="1"
                                    class="field-input max-w-28"
                                    :disabled="saving"
                                />
                                <span class="text-gray-400 whitespace-nowrap">
                                    {{ $t("settings.cleanupJob.days") }}
                                </span>
                            </div>
                            <p class="mt-1 text-xs text-muted">
                                {{ $t("settings.cleanupJob.gracePeriodHint") }}
                            </p>
                        </div>
                    </div>
                </div>
            </template>
            <section v-if="!section || section === 'playback'" class="surface-panel space-y-5 p-5 sm:p-6">
                <h3 class="text-xl font-semibold">{{ $t("items.viewingSettings") }}</h3>
                <div class="setting-line">
                    <label for="watched-threshold" class="field-label">{{ $t("items.watchedThreshold") }}</label
                    ><input
                        id="watched-threshold"
                        v-model.number="formData.watched_threshold_percent"
                        type="number"
                        min="1"
                        max="100"
                        class="field-input max-w-36"
                        :disabled="saving"
                    />
                    <p class="text-xs leading-5 text-muted">{{ $t("items.watchedThresholdHelp") }}</p>
                </div>
                <div class="setting-line">
                    <label for="next-up-retention" class="field-label">{{ $t("items.retention") }}</label
                    ><input
                        id="next-up-retention"
                        v-model.number="formData.next_up_retention_days"
                        type="number"
                        min="0"
                        max="36500"
                        class="field-input max-w-36"
                        :disabled="saving"
                    />
                    <p class="text-xs leading-5 text-muted">{{ $t("items.retentionHelp") }}</p>
                </div>
            </section>

            <!-- Hardware Transcoding Settings -->
            <div v-if="!section || section === 'transcoding'" class="surface-panel p-5 sm:p-6">
              <div class="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between mb-4">
                <label class="flex items-center gap-3 cursor-pointer">
                  <input id="hardware-acceleration" v-model="acceleration" role="switch" :aria-checked="acceleration" type="checkbox"
                    class="admin-switch shrink-0" :disabled="saving" />
                  <span class="text-lg font-semibold text-white">{{ $t('settings.hardwareTranscoding.title') }}</span>
                </label>
                <button v-if="acceleration" type="button"
                  @click="loadHardwareStatus(true)"
                  :disabled="hardwareLoading || saving"
                  class="button-secondary"
                >
                  {{ hardwareLoading ? $t('common.loading') : $t('settings.hardwareTranscoding.refresh') }}
                </button>
              </div>

              <p v-if="!acceleration" class="text-sm text-muted">{{ $t('settings.gpu.softwareOnly') }}</p>
              <div v-else class="space-y-4">
                <div v-if="hardwareError" class="text-sm text-red-400">
                  {{ hardwareError }}
                </div>

                <div v-else-if="hardwareStatus" class="space-y-3">
                  <div v-if="hardwareStatus.devices.length === 0" class="text-sm text-muted">
                    {{ $t('settings.hardwareTranscoding.noDevices') }}
                  </div>

                  <GpuSettings v-model="displayedPolicy" :devices="hardwareStatus.devices" :disabled="saving" />

                  <div v-if="hardwareStatus.warnings.length" class="space-y-1 text-xs text-yellow-300">
                    <p>{{ $t('settings.gpu.detectionWarning') }}</p>
                  </div>
                </div>
              </div>
            </div>

            <!-- Save button -->
            <div class="flex justify-end gap-4">
                <button
                    type="button"
                    @click="loadSettings"
                    :disabled="saving"
                    class="px-6 py-2 bg-surface-raised hover:bg-gray-600 disabled:bg-surface disabled:cursor-not-allowed text-white rounded-md transition-colors"
                >
                    {{ $t("common.cancel") }}
                </button>
                <button
                    type="button"
                    @click="saveSettings"
                    :disabled="saving || !hasChanges"
                    class="px-6 py-2 bg-primary-600 hover:bg-primary-700 disabled:bg-gray-600 disabled:cursor-not-allowed text-white rounded-md transition-colors"
                >
                    {{ saving ? $t("settings.saving") : $t("common.save") }}
                </button>
            </div>
            <UnraidNotifications v-if="!section || section === 'settings'" />
            <WindowsUpdates v-if="!section || section === 'settings'" />
            <RemoteAccess v-if="!section || section === 'settings'" />
            <ManagerSettings v-if="!section || section === 'settings'" />
        </div>
    </div>
</template>
<style scoped>
.setting-lines > div + div,
.setting-line + .setting-line {
    border-top: 1px solid var(--color-outline);
    padding-top: 16px;
    margin-top: 16px;
}
.setting-line,
.setting-lines > div:has(> label) {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: center;
    gap: 4px 20px;
}
.setting-line p,
.setting-lines > div:has(> label) p {
    grid-column: 1;
    margin: 0;
}
.setting-line label,
.setting-lines label {
    margin: 0;
}
.setting-line input,
.setting-lines > div:has(> label) > :is(select, div) {
    grid-column: 2;
    grid-row: 1/3;
    max-width: 235px;
    justify-self: end;
}
.setting-line input {
    max-width: 100px;
}
.settings-panel .field-input {
    width: auto;
    padding: 9px 12px;
    font-size: 14px;
}
@media (max-width: 760px) {
    .setting-line,
    .setting-lines > div:has(> label) {
        display: flex;
        flex-direction: column;
        align-items: start;
        gap: 8px;
    }
}
</style>
