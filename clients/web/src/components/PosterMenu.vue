<script lang="ts">
export const posterAction = "absolute bottom-0 flex size-9 cursor-pointer items-center justify-center bg-transparent text-gray-300 hover:text-white focus-visible:text-white aria-expanded:text-white drop-shadow-[0_1px_2px_rgba(0,0,0,0.9)] opacity-0 motion-safe:transition-opacity group-hover/poster:opacity-100 group-has-[.poster-select:hover]/select:opacity-100 focus-visible:opacity-100 focus-visible:outline-2 focus-visible:outline-white aria-expanded:opacity-100 [@media(hover:none)]:opacity-100";
</script>

<script setup lang="ts">
import { nextTick, ref, useId, watch } from "vue";

const props = defineProps<{ inline?: boolean; label: string; title?: string; disabled?: boolean; busy?: boolean; keepMounted?: boolean }>();
const menuOpen = defineModel<boolean>({ default: false });
const trigger = ref<HTMLButtonElement | null>(null);
const menu = ref<HTMLElement | null>(null);
const menuId = useId();
const menuPosition = ref({ left: "0px", top: "0px" });

function dismissMenu() {
  menuOpen.value = false;
  trigger.value?.focus({ preventScroll: true });
}
async function toggleMenu() {
  const rect=trigger.value?.getBoundingClientRect();
  if(!rect)return;
  menuPosition.value={left:`${Math.max(8,Math.min(window.innerWidth-248,props.inline ? rect.left : rect.right-240))}px`,top:`${Math.max(8,Math.min(window.innerHeight-90,rect.bottom+8))}px`};
  const opening = !menuOpen.value;
  menuOpen.value = opening;
  if (!opening) return;
  await nextTick();
  positionMenu();
  menu.value?.querySelector("button")?.focus({ preventScroll: true });
}
function positionMenu() {
  const rect = trigger.value?.getBoundingClientRect();
  if (!menuOpen.value || !menu.value || !rect) return;
  const height = menu.value.offsetHeight;
  const top = rect.bottom + 8 + height > window.innerHeight - 8 ? rect.top - height - 8 : rect.bottom + 8;
  menuPosition.value.top = `${Math.max(8, top)}px`;
}
function closeMenu(event:Event){
  if (event.type === "scroll" && event.target === menu.value) return;
  if(event.type==="pointerdown" && event.target instanceof Node && (trigger.value?.contains(event.target) || menu.value?.contains(event.target)))return;
  menuOpen.value=false;
}
function handleKey(event:KeyboardEvent){if(event.key==="Escape" && menuOpen.value){event.stopPropagation();menuOpen.value=false;trigger.value?.focus();}}
watch(menuOpen,(open,_,onCleanup)=>{
  if(!open)return;
  document.addEventListener("pointerdown",closeMenu);window.addEventListener("resize",closeMenu);window.addEventListener("scroll",closeMenu,true);
  onCleanup(()=>{document.removeEventListener("pointerdown",closeMenu);window.removeEventListener("resize",closeMenu);window.removeEventListener("scroll",closeMenu,true);});
});

defineExpose({ toggleMenu, dismissMenu, positionMenu, menuPosition });
</script>

<template>
    <button ref="trigger" type="button" class="watch-state-trigger" :class="inline ? 'inline-flex size-9 shrink-0 items-center justify-center rounded-sm text-muted hover:bg-white/5 hover:text-white aria-expanded:bg-white/10 aria-expanded:text-white' : [posterAction, 'right-0']" :aria-label="label" :aria-controls="menuId" :aria-expanded="menuOpen" :disabled="disabled" :aria-busy="busy" :title="title ?? label" @click="toggleMenu" @keydown="handleKey"><svg aria-hidden="true" class="size-5" viewBox="0 0 24 24" fill="currentColor"><circle cx="5" cy="12" r="2"/><circle cx="12" cy="12" r="2"/><circle cx="19" cy="12" r="2"/></svg></button>
    <Teleport to="body">
      <fieldset v-if="menuOpen || keepMounted" v-show="menuOpen" :id="menuId" ref="menu" @keydown="handleKey" class="fixed min-w-0 z-[70] w-60 max-h-[calc(100dvh-1rem)] overflow-y-auto rounded-sm border border-outline bg-surface p-1 text-foreground shadow-xl" :style="menuPosition">
        <slot :dismiss="dismissMenu" />
      </fieldset>
    </Teleport>
</template>
