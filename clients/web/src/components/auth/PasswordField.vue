<script setup lang="ts">
import { ref } from "vue";

import { generatePassword } from "@/services/passwords";
import CopyCredentials from "./CopyCredentials.vue";

const emit = defineEmits<{ generated: [value: string] }>();
function generate() {
  const password = generatePassword();
  model.value = password;
  emit("generated", password);
}

const model = defineModel<string>({ required: true });
defineProps<{
  id: string;
  label: string;
  autocomplete: "current-password" | "new-password";
  required?: boolean;
  help?: string;
  generateOption?: boolean;
  username?: string;
}>();
const visible = ref(false);
</script>

<template>
  <div class="space-y-2">
    <label :for="id" class="field-label">{{ label }}</label>
    <div class="relative">
      <input
        :id="id"
        v-model="model"
        :name="id"
        :type="visible ? 'text' : 'password'"
        :autocomplete="autocomplete"
        :required="required"
        :aria-describedby="help ? `${id}-help` : undefined"
        maxlength="1024"
        class="field-input pr-24"
      />
      <button
        type="button"
        class="absolute inset-y-1 right-1 rounded-lg px-3 text-xs font-semibold text-gray-300 hover:bg-white/10 hover:text-white"
        :aria-pressed="visible"
        :aria-controls="id"
        @click="visible = !visible"
      >
        {{ visible ? $t('auth.hidePassword') : $t('auth.showPassword') }}
      </button>
    </div>
    <div v-if="generateOption" class="flex flex-wrap gap-x-4 gap-y-2 text-xs">
      <button type="button" class="text-primary-300 hover:underline" @click="generate">{{ $t('recovery.generate') }}</button>
      <CopyCredentials v-if="model" :password="model" :username="username" />
    </div>
    <p v-if="help" :id="`${id}-help`" class="text-xs leading-relaxed text-muted">{{ help }}</p>
  </div>
</template>
