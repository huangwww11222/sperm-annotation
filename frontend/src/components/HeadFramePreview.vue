<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import type { PixelBox } from '../annotation/bodyCrop'
import { readFrame } from '../stores/workspace/frames'
import WorkbenchFrameStrip from './WorkbenchFrameStrip.vue'
import LabelCanvas from './LabelCanvas.vue'

const props = defineProps<{
  mediaId: string
  backLabel: string
  width: number
  height: number
  frameCount: number
  boxes: ReadonlyMap<number, ReadonlyArray<{ id: string; box: PixelBox }>>
  startFrame?: number
  scanFrame?: number | null
  enhanced?: boolean
}>()
const emit = defineEmits<{ close: [] }>()

const canvas = ref<InstanceType<typeof LabelCanvas>>()
const clamp = (index: number) => Math.min(props.frameCount - 1, Math.max(0, index))
const frame = ref(clamp(props.startFrame ?? 0))
const requestedFrame = ref(frame.value + 1)
const attempt = ref(0), loaded = ref(false), error = ref(''), imageUrl = ref('')
const enlarged = ref(false)
const heads = computed(() => props.boxes.get(frame.value) ?? [])
const status = computed(() => {
  if (frame.value === props.scanFrame) return '查漏帧 · 不参与训练导出'
  if (!heads.value.length) return '本帧没有头框'
  return `${heads.value.length} 个头框`
})

onMounted(() => canvas.value?.focus())
watch(() => [props.mediaId, frame.value, props.enhanced, attempt.value] as const, ([mediaId, index, enhanced], _, invalidate) => {
  loaded.value = false
  imageUrl.value = ''
  error.value = ''
  let cancelled = false, url = ''
  invalidate(() => {
    cancelled = true
    if (url) URL.revokeObjectURL(url)
  })
  void readFrame(mediaId, index, enhanced ?? false).then(blob => {
    if (cancelled) return
    url = URL.createObjectURL(blob)
    imageUrl.value = url
  }).catch(() => { if (!cancelled) error.value = '无法读取这一帧' })
}, { immediate: true })

function seek(index: number) {
  if (Number.isFinite(index)) frame.value = clamp(Math.trunc(index))
  requestedFrame.value = frame.value + 1
}
function keydown(event: KeyboardEvent) {
  if (event.key === 'Escape') { event.preventDefault(); emit('close'); return }
  if (event.ctrlKey || event.metaKey || event.altKey || (event.target as HTMLElement)?.closest('input')) return
  if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
  event.preventDefault()
  seek(frame.value + (event.key === 'ArrowLeft' ? -1 : 1))
}
function titleOf(index: number) {
  return `第 ${index + 1} 帧 · ${props.boxes.get(index)?.length ?? 0} 个头框`
}
function flagsOf(index: number) {
  return index === props.scanFrame ? ['check'] : []
}
</script>

<template>
  <LabelCanvas ref="canvas" title="头框预览" :back-label="backLabel" :width="width" :height="height"
    :zoom="enlarged ? 2 : 1" @close="emit('close')" @keydown.stop="keydown">
    <template #tools>
      <span class="head-preview-count" role="status">第 {{ frame + 1 }} / {{ frameCount }} 帧 · {{ status }}</span>
      <button class="btn-secondary" :aria-pressed="enlarged" @click="enlarged = !enlarged">
        {{ enlarged ? '适应画面' : '放大 2×' }}
      </button>
    </template>

    <div v-if="imageUrl" :key="imageUrl" class="head-preview-layer" :aria-busy="!loaded && !error">
      <img :src="imageUrl" :alt="`第 ${frame + 1} 帧`" @load="loaded = true" @error="error = '无法显示这一帧'; loaded = false" />
      <svg v-if="loaded" :viewBox="`0 0 ${width} ${height}`" aria-hidden="true">
        <rect v-for="(head, index) in heads" :key="index" :data-head-id="head.id"
          :x="head.box[0]" :y="head.box[1]" :width="head.box[2] - head.box[0]" :height="head.box[3] - head.box[1]"
          fill="none" stroke="#66ffdc" stroke-width="2" vector-effect="non-scaling-stroke">
          <title>{{ head.id }}</title>
        </rect>
      </svg>
    </div>
    <template #status>
      <div v-if="error" class="head-preview-message" role="alert">
        {{ error }} <button class="btn-secondary" @click="attempt++">重试</button>
      </div>
      <p v-else-if="!loaded" class="head-preview-message" role="status">正在读取第 {{ frame + 1 }} 帧…</p>
    </template>
    <template #bottom>
      <button class="btn-secondary" :disabled="frame === 0" @click="seek(frame - 1)">上一帧</button>
      <form class="head-preview-jump" @submit.prevent="seek(requestedFrame - 1)">
        <input v-model.number="requestedFrame" type="number" min="1" :max="frameCount" step="1" aria-label="输入预览帧号"
          @change="seek(requestedFrame - 1)" />
      </form>
      <button class="btn-secondary" :disabled="frame + 1 === frameCount" @click="seek(frame + 1)">下一帧</button>
      <WorkbenchFrameStrip :frame-count="frameCount" :current="frame" :priority="['ai','empty']"
        :kind-of="index => boxes.get(index)?.length ? 'ai' : 'empty'" :title-of="titleOf" :flags-of="flagsOf" @seek="seek" />
    </template>
  </LabelCanvas>
</template>

<style scoped>
.head-preview-count { margin-left: auto; font-variant-numeric: tabular-nums; }
.head-preview-message {
  position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; gap: 10px;
  background: var(--canvas); color: var(--canvas-ink, #fff);
}
.head-preview-layer, .head-preview-layer img, .head-preview-layer svg { position: absolute; inset: 0; width: 100%; height: 100%; }
.head-preview-layer svg { pointer-events: none; }
.head-preview-layer svg rect { pointer-events: stroke; }
.head-preview-jump input { width: 6ch; padding: 4px 5px; border: 1px solid var(--line); border-radius: var(--radius-sm); }
</style>
