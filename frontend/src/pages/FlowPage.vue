<script setup lang="ts">
// Microfluidic mode (decision 0008): every target of a short clip is judged once, not frame by frame.
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import BodyCropEditor from '../components/BodyCropEditor.vue'
import HeadFramePreview from '../components/HeadFramePreview.vue'
import { flowApi, type FlowBodies, type FlowFailure } from '../api/flowApi'
import type { BodyCropItem, PixelBox } from '../annotation/bodyCrop'
import AppIcon from '../components/AppIcon.vue'
import WorkbenchShell from '../components/WorkbenchShell.vue'
import FlowCards from '../flow/FlowCards.vue'
import FlowCompare from '../flow/FlowCompare.vue'
import FlowDone from '../flow/FlowDone.vue'
import FlowExport from '../flow/FlowExport.vue'
import FlowLibrary from '../flow/FlowLibrary.vue'
import FlowMove from '../flow/FlowMove.vue'
import FlowRescreen from '../flow/FlowRescreen.vue'
import FlowScan from '../flow/FlowScan.vue'
import FlowWall from '../flow/FlowWall.vue'
import { ANSWERS, donePart, nextTodo, stateText, type FlowItem, type FlowStep } from '../flow/flowLogic'
import { helpOpen } from '../help/guide'
import { addLeaveGuard } from '../router'
import { useFlow } from '../stores/flow'
import { importPlan } from '../stores/importQueue'
import { dismissToast, showToast, toast } from '../stores/workspace/state'
import { confirmRequest } from '../utils/confirmDialog'
import '../flow/flow.css'

const flow = useFlow()
const { items, current, detail, loading, loadError, step, mode, view, playing, unsaved, sending, saveError } = flow
const drawer = ref(true), moving = ref(false), exporting = ref(false)
const rescreening = ref(false)

const bodies = ref<FlowBodies | null>(null), preview = ref<FlowBodies | null>(null), framesLoading = ref(false)
const labelMedia = ref('')
const bodySaving = ref(false)
const labelCanvasOpen = computed(() => !!(preview.value || bodies.value))
const flowStage = ref<HTMLElement | null>(null)
function closeLabelCanvas() {
  const tool = preview.value ? 'preview-heads' : 'label-body'
  preview.value = null
  bodies.value = null
  void nextTick(() => flowStage.value?.querySelector<HTMLElement>(`[data-testid="${tool}"]`)?.focus({ preventScroll: true }))
}
const previewHeads = computed(() => {
  const frames = new Map<number, { id: string; box: PixelBox }[]>()
  for (const item of preview.value?.items ?? []) {
    const heads = frames.get(item.frameIndex) ?? []
    heads.push({ id: item.targetId, box: item.head })
    frames.set(item.frameIndex, heads)
  }
  return frames
})
async function openLabels(view: 'body' | 'preview') {
  const media = current.value
  if (!media || framesLoading.value) return
  framesLoading.value = true
  try {
    if (!await flow.flush()) throw new Error('还有判定没存上，先重试保存')
    const result = await flowApi.bodies(media.mediaId)
    if (mode.value !== 'judge' || media.mediaId !== current.value?.mediaId) return
    if (current.value.progress?.runId && current.value.progress.runId !== result.runId)
      throw new Error('检索结果已更新，请重新打开预览')
    labelMedia.value = media.mediaId
    if (view === 'preview') preview.value = result
    else if (result.items.length) bodies.value = result
    else showToast('这段视频没有已确认的精子头框', 'info')
    if (labelCanvasOpen.value) drawer.value = false
  } catch (error) {
    if (media.mediaId === current.value?.mediaId) showToast((error as FlowFailure).message || '标注读取失败，请重试', 'warning')
  } finally {
    framesLoading.value = false
  }
}
watch([() => current.value?.mediaId, () => current.value?.progress?.runId, mode], () => {
  preview.value = null
  bodies.value = null
  bodySaving.value = false
})
async function saveBody(item: BodyCropItem, box: PixelBox | null) {
  const state = bodies.value
  if (!state) return
  const result = await flowApi.saveBody(labelMedia.value, state.runId, item, box)
  item.bbox = result.bbox
}

const ask = computed(() => mode.value === 'recheck' && step.value === 'done' ? ['对比两次', detail.value?.differences ? '两次不一致的，定一个' : ''] : ({
  scan: ['点出像精子的头', '这一帧先不给候选，用来量漏标'],
  wall: ['点出像精子的', '仅显示最高置信度 ≥ 0.5 的目标，拿不准也点上'],
  cards: ['是精子吗？', '看得到尾巴才算；看不清有没有尾巴，选看不清'],
  done: ['这一段判完了', ''],
} as Record<FlowStep, string[]>)[step.value])

/** Steps of this video, in order; a finished one can be opened again. */
const steps = computed(() => {
  const p = detail.value?.progress
  if (!p) return []
  const recheck = mode.value === 'recheck' ? detail.value?.recheck : null, shown = !!recheck && recheck.state !== 'open'
  // With a re-check the first round is fixed; once compared, so is the second.
  const fixed = shown || (mode.value === 'judge' && !!(current.value?.recheck ?? detail.value?.recheck))
  const out: { key: FlowStep; name: string; done: boolean; open: boolean }[] = []
  if (p.scanNeeded) out.push({ key: 'scan', name: '查漏', done: p.scanDone, open: !fixed })
  const wallOpen = !p.scanNeeded || p.scanDone
  out.push({ key: 'wall', name: '挑', done: p.pagesDone >= p.pages, open: wallOpen && p.pages > 0 && !fixed })
  out.push({ key: 'cards', name: '判', done: p.state === 'done', open: wallOpen && p.second !== null && !fixed })
  if (recheck) out.push({ key: 'done', name: '对比', done: recheck.state === 'done', open: p.state === 'done' })
  return out
})
const jump = (key: FlowStep) => { if (key !== step.value) flow.goTo(key) }

const wall = ref<InstanceType<typeof FlowWall> | null>(null), cards = ref<InstanceType<typeof FlowCards> | null>(null), scan = ref<InstanceType<typeof FlowScan> | null>(null), compare = ref<InstanceType<typeof FlowCompare> | null>(null)
function keydown(event: KeyboardEvent) {
  if (labelCanvasOpen.value || event.ctrlKey || event.metaKey || event.altKey || helpOpen.value || moving.value || exporting.value || rescreening.value || importPlan.value || confirmRequest.value) return
  const target = event.target as HTMLElement
  if (['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName)) return
  const key = event.key.toLowerCase(), act = (run: () => unknown) => { event.preventDefault(); if (!event.repeat) run() }
  const onButton = target.tagName === 'BUTTON' || target.getAttribute('role') === 'button'
  if (key === 'm') return act(() => { drawer.value = !drawer.value })
  if (key === 'enter' && !current.value && todo.value && !onButton) return act(() => flow.openNext())
  if (!detail.value || loading.value) return
  if (key === 'e' && step.value !== 'done') return act(() => { view.value = view.value === 'e' ? 'r' : 'e' })
  if (key === 'p' && step.value === 'wall') return act(() => { playing.value = !playing.value })
  // Enter on something reached with Tab acts on that thing only.
  if (step.value === 'wall') {
    if ((key === 'enter' && !onButton) || key === 'arrowright') return act(() => wall.value?.next())
    if (key === 'arrowleft' || key === 'backspace') return act(() => wall.value?.previous())
  } else if (step.value === 'cards') {
    const answer = ANSWERS[Number(key) - 1]
    if (answer) return act(() => cards.value?.choose(answer.key))
    if (key === 'arrowleft' || key === 'backspace') return act(() => cards.value?.previous())
  } else if (step.value === 'scan') {
    if (key === 'enter' && !onButton) return act(() => scan.value?.next())
    if (key === 'arrowleft' || key === 'backspace') return act(() => scan.value?.previous())
  } else if (mode.value === 'recheck') {
    const answer = ANSWERS[Number(key) - 1]
    if (answer) return act(() => compare.value?.choose(answer.key))
    if (key === 'arrowleft' || key === 'backspace') return act(() => compare.value?.previous())
    if (key === 'enter' && !onButton) return act(() => compare.value?.next())
  } else if (key === 'enter' && !onButton) return act(() => flow.openNext())
}

async function select(item: FlowItem) {
  if (bodySaving.value) { showToast('全身框正在保存，请稍候', 'info'); return }
  ;(document.activeElement as HTMLElement | null)?.blur()
  if (item.mediaId === current.value?.mediaId && detail.value) return
  if (!(await flow.open(item.mediaId))) showToast('上一段还有判定没存上，先重试保存', 'warning')
}
// A video opens by itself once its targets are found.
watch(() => [current.value?.mediaId, current.value?.state, current.value?.progress?.runId], () => {
  const item = current.value, ready = item && !['new', 'finding', 'failed'].includes(item.state)
  if (mode.value === 'judge' && ready && !loading.value && detail.value?.progress.runId !== item.progress?.runId) void flow.reload()
})

const guard = addLeaveGuard(async () => {
  if (bodySaving.value) { showToast('全身框正在保存，请稍候', 'info'); return false }
  const saved = await flow.flush()
  if (!saved) showToast('还有判定没存上，先重试保存', 'warning')
  return saved
})
const beforeUnload = (event: BeforeUnloadEvent) => { if (unsaved.value || bodySaving.value) { event.preventDefault(); event.returnValue = '' } }
let stops: (() => void)[] = []
onMounted(() => {
  stops = [flow.startPolling(), flow.startClock()]
  window.addEventListener('keydown', keydown)
  window.addEventListener('beforeunload', beforeUnload)
})
onUnmounted(() => {
  stops.forEach(stop => stop()); guard()
  window.removeEventListener('keydown', keydown)
  window.removeEventListener('beforeunload', beforeUnload)
})
const tools = computed(() => !!detail.value && step.value !== 'done')
const todo = computed(() => nextTodo(items.value, null))
const idle = computed(() => {
  if (!flow.listReady.value) return ''
  if (todo.value) return `还有 ${items.value.filter(item => ['scan', 'wall', 'cards'].includes(item.state)).length} 段要判`
  return flow.finding.value ? '正在找目标，找好就能判' : items.value.length ? '都判完了' : '导入微流控视频开始'
})
/** A mouse click leaves no focus behind: Enter then always means the one big button, never the tile clicked last. */
const letGo = (event: MouseEvent) => { if (event.detail > 0) (document.activeElement as HTMLElement | null)?.blur() }
</script>

<template>
  <WorkbenchShell v-model:drawer-open="drawer" name="flow" drawer-label="微流控视频" :drawer-count="items.length" :drawer-busy="flow.finding.value || bodySaving" :canvas-expanded="labelCanvasOpen" no-inspector>
    <template #context>
      <strong v-if="current" :title="current.videoName">{{ current.videoName }}</strong><strong v-else>微流控</strong>
      <span v-if="detail" class="shell-meta">{{ current?.frameCount }} 帧 · {{ detail.progress.targets }} 个目标</span>
      <span v-if="unsaved && !saveError" class="save-indicator">保存中…</span>
      <span v-else-if="detail && !saveError" class="save-indicator">已保存</span>
      <button class="btn-primary flow-export-open" data-testid="flow-export-open" :disabled="bodySaving" @click="exporting = true"><AppIcon name="upload" :size="15" />导出数据集</button>
    </template>
    <template #drawer><FlowLibrary @open="select" @move="moving = true" @rescreen="rescreening = true" /></template>
    <template #canvas>
      <HeadFramePreview v-if="preview" :media-id="labelMedia" back-label="返回判定"
        :width="preview.width" :height="preview.height" :frame-count="preview.frameCount" :scan-frame="preview.scanFrame"
        :boxes="previewHeads" :enhanced="view === 'e'" @close="closeLabelCanvas" />
      <BodyCropEditor v-if="bodies" :media-id="labelMedia" back-label="返回判定" :width="bodies.width" :height="bodies.height"
        :items="bodies.items" :start-at="Math.max(0, bodies.items.findIndex(item => !item.bbox))"
        :save="saveBody" @close="closeLabelCanvas" @saving="bodySaving = $event" />
      <div v-show="!labelCanvasOpen" ref="flowStage" class="flow-stage" data-testid="flow-stage" @click.capture="letGo">
        <div v-if="saveError" class="flow-save-error" role="alert"><AppIcon name="alert" :size="16" />{{ unsaved }} 项判定没存上：{{ saveError }}<button class="flow-quiet" :disabled="sending" @click="flow.flush">重试</button></div>
        <template v-if="detail">
          <header class="flow-head">
            <ol class="flow-steps"><li v-if="mode === 'recheck'"><b class="flow-badge">复查</b></li><li v-for="(entry, index) in steps" :key="entry.key"><button :class="{ on: entry.key === step, done: entry.done }" :disabled="!entry.open" :aria-current="entry.key === step ? 'step' : undefined" :data-testid="`flow-step-${entry.key}`" @click="jump(entry.key)"><i>{{ entry.done ? '✓' : index + 1 }}</i>{{ entry.name }}</button></li></ol>
            <div class="flow-ask"><h1>{{ ask?.[0] }}</h1><p>{{ ask?.[1] }}</p></div>
            <div class="flow-tools">
              <template v-if="mode === 'judge' && detail.progress.state === 'done'">
                <button class="flow-quiet" data-testid="preview-heads" :disabled="framesLoading" @click="openLabels('preview')">头框预览</button>
                <button class="flow-quiet" data-testid="label-body" :disabled="framesLoading" @click="openLabels('body')">全身框</button>
              </template>
              <template v-if="mode === 'recheck'"><button class="flow-quiet" title="先退出，以后接着复查" data-testid="flow-recheck-leave" @click="flow.leaveRecheck">退出复查</button><button v-if="detail.recheck?.state !== 'done'" class="flow-quiet" @click="flow.cancelRecheck">作废</button></template>
              <template v-if="tools || mode === 'recheck'">
                <button class="flow-tool" :class="{ on: view === 'e' }" :aria-pressed="view === 'e'" title="增强对比 (E)" aria-label="增强对比" @click="view = view === 'e' ? 'r' : 'e'"><AppIcon name="contrast" :size="17" /></button>
                <button v-if="step === 'wall'" class="flow-tool" :class="{ on: playing }" :aria-pressed="playing" :title="playing ? '停住小图 (P)' : '播放小图 (P)'" :aria-label="playing ? '停住小图' : '播放小图'" @click="playing = !playing"><AppIcon :name="playing ? 'pause' : 'play'" :size="17" /></button>
              </template>
            </div>
          </header>
          <FlowScan v-if="step === 'scan'" ref="scan" />
          <FlowWall v-else-if="step === 'wall'" ref="wall" />
          <FlowCards v-else-if="step === 'cards'" ref="cards" />
          <FlowCompare v-else-if="mode === 'recheck'" ref="compare" />
          <FlowDone v-else @export="exporting = true" />
        </template>
        <div v-else class="flow-empty">
          <template v-if="!current"><AppIcon name="film" :size="36" /><h3>{{ idle }}</h3><button v-if="todo" class="flow-primary" data-testid="flow-start" @click="flow.openNext">开始判 <kbd>Enter</kbd></button></template>
          <template v-else-if="current.state === 'finding'"><h3>{{ stateText(current).text }}</h3><div class="flow-bar"><i :style="{ width: `${Math.round(donePart(current) * 100)}%` }" /></div><p>可以先判别的视频</p></template>
          <template v-else-if="current.state === 'failed' || current.state === 'new'"><h3>{{ stateText(current).text }}</h3><p v-if="current.task?.message && current.state === 'failed'">{{ current.task.message }}</p><button class="flow-primary" data-testid="flow-find" @click="flow.find(current)">{{ current.state === 'failed' ? '重试' : '找目标' }}</button></template>
          <template v-else-if="loadError"><h3>没打开</h3><p>{{ loadError }}</p><button class="flow-primary" @click="flow.reload()">重试</button></template>
          <p v-else>正在打开…</p>
        </div>
        <Transition name="toast"><div v-if="toast" :key="toast.id" class="status-toast" :class="`toast-${toast.tone}`" role="status" data-testid="status-toast"><span class="notice-icon"><AppIcon :name="toast.tone === 'success' ? 'check' : toast.tone === 'info' ? 'info' : 'alert'" :size="14" /></span><span>{{ toast.message }}</span><button class="notice-close" aria-label="关闭提示" @click="dismissToast"><AppIcon name="close" :size="13" /></button></div></Transition>
      </div>
    </template>
  </WorkbenchShell>
  <FlowMove v-if="moving" @close="moving = false" />
  <FlowRescreen v-if="rescreening" @close="rescreening = false" />
  <FlowExport v-if="exporting" @close="exporting = false" />
</template>
