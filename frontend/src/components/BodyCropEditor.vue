<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { adjustBodyBox, bodyCrop, coversHead, oppositeCorners, type BodyCropItem, type BodyProposal, type PixelBox, type PixelPoint } from '../annotation/bodyCrop'
import type { Handle } from '../annotation/geometry'
import { trackApi } from '../api/trackApi'
import { readFrame } from '../stores/workspace/frames'
import LabelCanvas from './LabelCanvas.vue'

const props = defineProps<{
  mediaId: string; width: number; height: number; items: BodyCropItem[]; startAt: number
  hasNextFrame?: boolean; frameLoading?: boolean; backLabel: string
  save: (item: BodyCropItem, box: PixelBox | null) => Promise<void>
}>()
const emit = defineEmits<{ close: []; nextFrame: []; saving: [active: boolean] }>()
const canvas = ref<InstanceType<typeof LabelCanvas>>()
const picture = ref<SVGSVGElement>()
const pictureWidth = ref(0)
const index = ref(props.startAt), view = ref(0), enhanced = ref(false), busy = ref(false), error = ref('')
const loadError = ref('')
const locked = computed(() => busy.value || props.frameLoading)
watch(busy, value => emit('saving', value), { flush: 'sync' })
const pending = ref<{ box: PixelBox | null } | null>(null)
const first = ref<PixelPoint | null>(null), pointer = ref<PixelPoint | null>(null)
const frozenCrop = ref<PixelBox | null>(null)
const proposal = ref<BodyProposal | null>(null)
const adjusted = ref<PixelBox | null>(null)
const boxesHidden = ref(false), redrawing = ref(false)
const drag = ref<{
  id: number; handle: Handle | null; box: PixelBox; crop: PixelBox
  start: PixelPoint; scale: PixelPoint
} | null>(null)
const proposalLoading = ref(false), proposalFailed = ref(false), proposalRetry = ref(0)
const url = ref(''), ready = ref(false), frameRetry = ref(0)
const item = computed(() => props.items[index.value])
const completed = computed(() => props.items.filter(entry => entry.bbox).length)
const suggested = computed(() => proposal.value?.bbox ? adjusted.value ?? proposal.value.bbox : null)
const editableSuggestion = computed(() => !first.value && !redrawing.value ? suggested.value : null)
const canAccept = computed(() => !!editableSuggestion.value && !!item.value &&
  coversHead(editableSuggestion.value, item.value.head))
const crop = computed<PixelBox | null>(() => {
  if (!item.value) return null
  if (drag.value) return drag.value.crop
  if (frozenCrop.value) return frozenCrop.value
  if (view.value === 2) return [0, 0, props.width, props.height]
  const base = bodyCrop(item.value.head, props.width, props.height, view.value === 1)
  const box = suggested.value || item.value.bbox
  if (!box) return base
  const margin = 12
  return [Math.max(0, Math.min(base[0], box[0] - margin)), Math.max(0, Math.min(base[1], box[1] - margin)),
    Math.min(props.width, Math.max(base[2], box[2] + margin)), Math.min(props.height, Math.max(base[3], box[3] + margin))]
})
const cropWidth = computed(() => crop.value ? crop.value[2] - crop.value[0] : 1)
const cropHeight = computed(() => crop.value ? crop.value[3] - crop.value[1] : 1)
const handleRadius = computed(() => 7 * cropWidth.value / (pictureWidth.value || 600))
const draft = computed(() => first.value && pointer.value ? oppositeCorners(first.value, pointer.value) : null)
const handles = computed<{ id: Handle; x: number; y: number }[]>(() => {
  if (!editableSuggestion.value) return []
  const [left, top, right, bottom] = editableSuggestion.value
  return [{ id: 'nw', x: left, y: top }, { id: 'ne', x: right, y: top },
    { id: 'sw', x: left, y: bottom }, { id: 'se', x: right, y: bottom }]
})
onMounted(() => canvas.value?.focus())

watch(picture, (svg, _, cleanup) => {
  if (!svg) return
  const measure = () => { pictureWidth.value = svg.getBoundingClientRect().width }
  measure()
  const observer = new ResizeObserver(measure)
  observer.observe(svg)
  cleanup(() => observer.disconnect())
})

watch(() => [props.mediaId, item.value?.frameIndex, frameRetry.value, enhanced.value] as const, ([mediaId, frame, , useEnhanced], _, cleanup) => {
  loadError.value = ''
  url.value = ''
  ready.value = false
  if (frame == null) return
  let live = true, objectUrl = ''
  cleanup(() => { live = false; if (objectUrl) URL.revokeObjectURL(objectUrl) })
  void readFrame(mediaId, frame, useEnhanced).then(blob => {
    if (!live) return
    objectUrl = URL.createObjectURL(blob)
    url.value = objectUrl
  }).catch(() => { if (live) loadError.value = '读取画面失败' })
}, { immediate: true })

watch([
  () => props.mediaId,
  () => item.value && !item.value.bbox ? JSON.stringify([item.value.frameIndex, item.value.targetId, item.value.head]) : '',
  proposalRetry,
], (_, __, cleanup) => {
  proposal.value = null
  adjusted.value = null
  drag.value = null
  proposalLoading.value = false
  proposalFailed.value = false
  const current = item.value
  if (!current || current.bbox) return
  const controller = new AbortController()
  cleanup(() => controller.abort())
  const otherHeads = props.items
    .filter(entry => entry.frameIndex === current.frameIndex && entry.targetId !== current.targetId)
    .map(entry => entry.head)
    .slice(0, 1500)
  proposalLoading.value = true
  void trackApi.bodyProposal(props.mediaId, current.frameIndex, current.head, otherHeads, controller.signal)
    .then(result => { if (!controller.signal.aborted) proposal.value = result })
    .catch(() => { if (!controller.signal.aborted) proposalFailed.value = true })
    .finally(() => { if (!controller.signal.aborted) proposalLoading.value = false })
}, { immediate: true })

const reset = () => {
  first.value = null
  pointer.value = null
  frozenCrop.value = null
  drag.value = null
  error.value = ''
  pending.value = null
}
function jump(next: number) {
  index.value = next
  view.value = 0
  redrawing.value = false
  reset()
}
function startDrag(event: PointerEvent, handle: Handle | null) {
  const box = editableSuggestion.value, area = crop.value
  if (!box || !area || !ready.value || locked.value || boxesHidden.value || !event.isPrimary || event.button !== 0) return
  const rect = picture.value?.getBoundingClientRect()
  if (!rect?.width || !rect.height) return
  event.preventDefault()
  const target = event.currentTarget as SVGElement
  target.setPointerCapture(event.pointerId)
  drag.value = { id: event.pointerId, handle, box, crop: area,
    start: [event.clientX, event.clientY], scale: [cropWidth.value / rect.width, cropHeight.value / rect.height] }
}
function updatePointer(event: PointerEvent) {
  const gesture = drag.value
  if (!gesture) {
    if (first.value && !boxesHidden.value) pointer.value = point(event)
    return
  }
  if (event.pointerId !== gesture.id || locked.value) return
  const dx = (event.clientX - gesture.start[0]) * gesture.scale[0]
  const dy = (event.clientY - gesture.start[1]) * gesture.scale[1]
  adjusted.value = adjustBodyBox(gesture.box, dx, dy, props.width, props.height, gesture.handle)
  if (dx || dy) { error.value = ''; pending.value = null }
}
function endDrag(event: PointerEvent) {
  if (event.pointerId !== drag.value?.id) return
  updatePointer(event)
  drag.value = null
}
function cancelDrag(event?: PointerEvent) {
  if (!drag.value || (event && event.pointerId !== drag.value.id)) return
  adjusted.value = drag.value.box
  drag.value = null
}
function toggleBoxes() {
  cancelDrag()
  boxesHidden.value = !boxesHidden.value
}
function toggleRedraw() {
  redrawing.value = !redrawing.value && !first.value
  reset()
}
function acceptSuggestion() {
  if (!boxesHidden.value && !drag.value && canAccept.value && editableSuggestion.value) {
    void commit(editableSuggestion.value)
  }
}
function point(event: MouseEvent): PixelPoint | null {
  if (!crop.value) return null
  const rect = (event.currentTarget as SVGSVGElement).getBoundingClientRect()
  if (!rect.width || !rect.height) return null
  const map = (offset: number, extent: number, start: number, end: number, original: number) => {
    // The image boundary may sit between two screen pixels.
    if (start === 0 && offset <= 3) return 0
    if (end === original && offset >= extent - 3) return original
    return start + Math.max(0, Math.min(1, offset / extent)) * (end - start)
  }
  const [left, top, right, bottom] = crop.value
  return [map(event.clientX - rect.left, rect.width, left, right, props.width),
    map(event.clientY - rect.top, rect.height, top, bottom, props.height)]
}
async function commit(box: PixelBox | null) {
  const current = item.value
  if (!current || locked.value) return
  if (box && !coversHead(box, current.head)) {
    reset()
    error.value = '两个对角点须把整个头框和尾尖包在矩形内，请重选'
    return
  }
  busy.value = true
  pending.value = null
  error.value = ''
  try {
    await props.save(current, box)
    reset()
    if (box) {
      const next = props.items.findIndex((entry, n) => n > index.value && !entry.bbox)
      const wrap = props.items.findIndex((entry, n) => n < index.value && !entry.bbox)
      jump(next >= 0 ? next : wrap >= 0 ? wrap : props.items.length)
    }
  } catch (e) {
    pending.value = { box }
    error.value = (e as { message?: string })?.message || '全身框保存失败，请重试'
  } finally {
    busy.value = false
  }
}
function click(event: MouseEvent) {
  if (!ready.value || locked.value || boxesHidden.value || drag.value) return
  const pos = point(event)
  if (!pos) return
  if (!first.value) {
    const currentCrop = crop.value
    reset()
    frozenCrop.value = currentCrop
    first.value = pos
    pointer.value = pos
    return
  }
  pointer.value = pos
  void commit(oppositeCorners(first.value, pos))
}
function close() {
  if (!locked.value) emit('close')
}
function keydown(event: KeyboardEvent) {
  if (event.key.toLowerCase() === 'h' && !event.ctrlKey && !event.metaKey && !event.altKey && !event.repeat) {
    event.preventDefault()
    toggleBoxes()
    return
  }
  if (event.key !== 'Escape') return
  event.preventDefault()
  if (drag.value) cancelDrag()
  else if ((first.value || redrawing.value) && !locked.value) {
    redrawing.value = false
    reset()
  }
  else close()
}
</script>

<template>
  <LabelCanvas ref="canvas" title="全身框" :back-label="backLabel" :width="crop ? cropWidth : 0"
    :height="crop ? cropHeight : 0" :locked="locked" @close="close" @keydown.stop="keydown">
    <template #tools>
      <span class="body-crop-count" role="status">已标 {{ completed }} / {{ items.length }}<template v-if="item"> · 第 {{ item.frameIndex + 1 }} 帧 · 目标 {{ item.targetId }}</template></span>
      <template v-if="item">
        <button class="btn-secondary" :disabled="locked || !!drag" @click="view = (view + 1) % 3; reset()">
          {{ ['扩大取景', '查看全画面', '恢复局部'][view] }}
        </button>
        <button class="btn-secondary" :aria-pressed="enhanced" :disabled="locked || !!drag" @click="enhanced = !enhanced">增强</button>
        <button class="btn-secondary" data-testid="body-toggle-boxes" title="快捷键 H" @click="toggleBoxes">
          {{ boxesHidden ? '显示框' : '隐藏框' }}
        </button>
      </template>
    </template>

    <svg v-if="url && item && crop" :key="url" ref="picture" :style="{ visibility: ready ? 'visible' : 'hidden' }"
      class="body-crop-picture" :viewBox="[crop[0], crop[1], cropWidth, cropHeight].join(' ')"
      :class="{ 'body-crop-inspect': boxesHidden }" aria-label="全身标注画面"
      @click="click" @pointermove="updatePointer" @pointerleave="pointer = null"
      @pointerup="endDrag" @pointercancel="cancelDrag($event)" @lostpointercapture="cancelDrag($event)">
      <image :href="url" :width="width" :height="height" @load="ready = true" @error="ready = false; loadError = '无法显示画面'" />
      <g v-if="!boxesHidden" data-testid="body-box-overlays">
        <rect v-for="(box, i) in [item.head, item.bbox, draft]" v-show="box" :key="i"
          :x="box?.[0]" :y="box?.[1]" :width="box ? box[2] - box[0] : 0" :height="box ? box[3] - box[1] : 0"
          :stroke="['#69f8e8','#74bcff','#ffda6c'][i]" fill="none" stroke-width="2" vector-effect="non-scaling-stroke"
          :stroke-dasharray="i === 0 ? '3 3' : undefined" />
        <g v-if="editableSuggestion && proposal" @click.stop>
          <rect class="body-proposal-move" data-testid="body-suggested-box" :x="editableSuggestion[0]" :y="editableSuggestion[1]"
            :width="editableSuggestion[2] - editableSuggestion[0]" :height="editableSuggestion[3] - editableSuggestion[1]"
            stroke="#b0f68c" fill="transparent" stroke-width="2" stroke-dasharray="7 4" vector-effect="non-scaling-stroke"
            @pointerdown.stop="startDrag($event, null)" />
          <polyline :points="proposal.tail.map(point => point.join(',')).join(' ')" fill="none"
            stroke="#b0f68c" stroke-width="1.5" vector-effect="non-scaling-stroke" />
          <circle v-for="corner in handles" :key="corner.id" :cx="corner.x" :cy="corner.y" :r="handleRadius"
            class="body-proposal-handle" :class="`body-proposal-${corner.id}`" :data-testid="`body-resize-${corner.id}`"
            fill="#b0f68c" stroke="#243921" stroke-width="1.5" vector-effect="non-scaling-stroke"
            @pointerdown.stop="startDrag($event, corner.id)" />
        </g>
        <circle v-if="first" :cx="first[0]" :cy="first[1]" :r="cropWidth / 220" fill="#ffda6c" />
      </g>
    </svg>
    <template #status>
      <div v-if="frameLoading || (item && !ready)" class="body-crop-status" :role="loadError ? 'alert' : 'status'">
        {{ frameLoading ? '正在切换原始帧…' : loadError || '正在读取画面…' }}
        <button v-if="loadError && !frameLoading" class="btn-secondary" @click="frameRetry++">重试读取</button>
      </div>
      <div v-else-if="!item" class="body-crop-status" role="status">
        {{ !items.length ? '当前帧没有头框' : completed === items.length ? '已标完' : '仍有未标目标' }}
      </div>
    </template>
    <template #bottom>
      <template v-if="item">
        <button class="btn-secondary" :disabled="locked || !!drag || index === 0" @click="jump(index - 1)">上一个</button>
        <button class="btn-secondary" :disabled="locked || !!drag" @click="jump(index + 1)">下一个</button>
        <button v-if="first" class="btn-secondary" :disabled="locked || boxesHidden" @click="reset">重选两点</button>
        <button v-if="suggested" class="btn-secondary" :disabled="locked || boxesHidden || !!drag" @click="toggleRedraw">
          {{ redrawing || first ? '返回建议框' : '两点重画' }}
        </button>
        <button v-if="item.bbox" class="btn-secondary" :disabled="locked" @click="commit(null)">清除全身框</button>
        <button v-if="editableSuggestion" class="btn-primary" data-testid="body-accept-proposal"
          :disabled="locked || !ready || boxesHidden || !!drag || !canAccept" @click="acceptSuggestion">确认建议框</button>
        <button v-if="proposalFailed && !first" class="btn-secondary" :disabled="locked" @click="proposalRetry++">重试建议</button>
        <span v-if="busy" role="status">正在保存…</span>
        <span v-else-if="!error" role="status">
          <template v-if="boxesHidden">框已隐藏，显示后可继续编辑</template>
          <template v-else-if="first">点矩形的对角</template>
          <template v-else-if="redrawing">点击矩形的第一个对角点</template>
          <template v-else-if="editableSuggestion && !canAccept">请调整矩形，使它包住完整头框和尾尖</template>
          <template v-else-if="editableSuggestion">拖框移动，拖四角改大小。确认前检查头框和尾尖</template>
          <template v-else-if="proposalLoading">正在生成建议框，也可点两个对角手动画框</template>
          <template v-else-if="proposalFailed">建议生成失败，可手动画框</template>
          <template v-else-if="proposal?.reason">未找到可靠的尾部，可手动画框或跳过</template>
          <template v-else>点两个对角，框住头部和尾尖</template>
        </span>
      </template>
      <template v-else>
        <button v-if="items.length" class="btn-secondary" :disabled="locked"
          @click="jump(completed < items.length ? items.findIndex(entry => !entry.bbox) : 0)">
          {{ completed < items.length ? '回到未标目标' : '查看已标目标' }}
        </button>
        <button v-if="hasNextFrame" class="btn-primary" :disabled="locked" @click="emit('nextFrame')">下一帧</button>
      </template>
      <div v-if="error" class="body-crop-error" role="alert">
        {{ error }} <button v-if="pending" class="btn-secondary" :disabled="locked" @click="commit(pending.box)">重试保存</button>
      </div>
    </template>
  </LabelCanvas>
</template>

<style scoped>
.body-crop-count { margin-left: auto; font-variant-numeric: tabular-nums; }
.body-crop-picture { position: absolute; inset: 0; width: 100%; height: 100%; display: block; overflow: hidden; cursor: crosshair; touch-action: none; }
.body-crop-picture * { pointer-events: none; }
.body-crop-inspect { cursor: default; }
.body-crop-picture .body-proposal-move { pointer-events: all; cursor: move; }
.body-crop-picture .body-proposal-handle { pointer-events: all; }
.body-proposal-nw, .body-proposal-se { cursor: nwse-resize; }
.body-proposal-ne, .body-proposal-sw { cursor: nesw-resize; }
.body-crop-status {
  position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; gap: 10px;
  background: var(--canvas); color: var(--canvas-ink, #fff);
}
.body-crop-error { color: var(--danger); }
</style>
