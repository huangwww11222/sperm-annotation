<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { useSize } from '../flow/useSize'

const props = withDefaults(defineProps<{
  title: string
  backLabel: string
  width?: number
  height?: number
  zoom?: number
  locked?: boolean
}>(), { width: 0, height: 0, zoom: 1 })
const emit = defineEmits<{ close: [] }>()
const back = ref<HTMLButtonElement>()
const viewport = ref<HTMLElement | null>(null)
const { width: availableWidth, height: availableHeight } = useSize(viewport)
const fit = computed(() => Math.min(availableWidth.value / (props.width || 1), availableHeight.value / (props.height || 1)))
const pictureStyle = computed(() => ({
  width: `${props.width * fit.value * props.zoom}px`,
  height: `${props.height * fit.value * props.zoom}px`,
}))

// Keep the centre visible when the user enlarges or fits a frame.
watch(() => props.zoom, async (zoom, previous) => {
  const area = viewport.value
  if (!area) return
  const x = area.scrollLeft + area.clientWidth / 2, y = area.scrollTop + area.clientHeight / 2
  await nextTick()
  area.scrollLeft = x * zoom / previous - area.clientWidth / 2
  area.scrollTop = y * zoom / previous - area.clientHeight / 2
})
function focus() { back.value?.focus({ preventScroll: true }) }
defineExpose({ focus })
</script>

<template>
  <section class="label-canvas" :aria-label="title" data-testid="label-canvas">
    <header class="label-canvas-tools">
      <button ref="back" class="btn-secondary" :disabled="locked" @click="emit('close')">{{ backLabel }}</button>
      <h2>{{ title }}</h2>
      <slot name="tools" />
    </header>
    <div ref="viewport" class="label-canvas-viewport" data-testid="label-canvas-viewport">
      <div v-if="width && height" class="label-canvas-centre">
        <div class="label-canvas-picture" :style="pictureStyle"><slot /></div>
      </div>
      <slot name="status" />
    </div>
    <footer v-if="$slots.bottom" class="label-canvas-bottom"><slot name="bottom" /></footer>
  </section>
</template>

<style scoped>
.label-canvas { display: flex; flex: 1; flex-direction: column; min-width: 0; min-height: 0; }
.label-canvas-tools, .label-canvas-bottom {
  display: flex; flex-wrap: wrap; align-items: center; flex: none; gap: 8px;
  padding: 6px 10px; background: var(--surface); color: var(--text);
}
.label-canvas-tools { border-bottom: 1px solid var(--line); }
.label-canvas-tools h2 { margin: 0; font-size: var(--fs-sm); font-weight: 650; }
.label-canvas-bottom { border-top: 1px solid var(--line); }
.label-canvas-viewport { position: relative; flex: 1; min-width: 0; min-height: 0; overflow: auto; background: var(--canvas); }
.label-canvas-centre {
  display: flex; align-items: center; justify-content: center;
  min-width: 100%; min-height: 100%; width: max-content; height: max-content;
}
.label-canvas-picture { position: relative; flex: none; }
</style>
