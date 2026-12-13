<script setup lang="ts">
import { computed, ref } from 'vue'
import { flowApi } from '../api/flowApi'
import { useFlow } from '../stores/flow'
import { createRequestId } from '../utils/browserCompat'
import { canRescreen } from './flowLogic'

const emit = defineEmits<{ close: [] }>()
const flow = useFlow()
const query = ref(''), selected = ref<string[]>([]), busy = ref(false), error = ref('')
const result = ref<Awaited<ReturnType<typeof flowApi.rescreen>> | null>(null)
const videos = computed(() => flow.items.value.filter(item => canRescreen(item) && !flow.hasDraft(item)))
const visible = computed(() => {
  const term = query.value.trim().toLowerCase()
  return videos.value.filter(item => (item.folderPath + '/' + item.videoName).toLowerCase().includes(term))
})
const chosen = computed(() => videos.value.filter(item => selected.value.includes(item.mediaId)))
const all = computed(() => visible.value.length > 0 && visible.value.every(item => selected.value.includes(item.mediaId)))
function toggleAll() {
  const ids = new Set(visible.value.map(item => item.mediaId))
  selected.value = all.value ? selected.value.filter(id => !ids.has(id)) : [...new Set([...selected.value, ...ids])]
}
let lastRequest = '', requestId = ''
async function submit() {
  busy.value = true
  error.value = ''
  try {
    if (!await flow.flush()) throw new Error('还有判定未保存，请先重试保存')
    const entries = chosen.value.map(item => ({ mediaId: item.mediaId, runId: item.progress!.runId }))
    if (!entries.length) throw new Error('所选视频的进度已变化，请重新选择')
    const signature = JSON.stringify(entries)
    if (lastRequest !== signature) {
      lastRequest = signature
      requestId = createRequestId()
    }
    result.value = await flowApi.rescreen(entries, requestId)
    if (flow.currentId.value && result.value.queued.includes(flow.currentId.value)) await flow.open(null)
  } catch (e) {
    error.value = (e as Error).message || '提交失败，请重试'
  } finally {
    await flow.load()
    busy.value = false
  }
}
</script>

<template>
  <Teleport to="body">
    <div class="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-6" @keydown.esc.prevent="!busy && emit('close')">
      <section class="app-dialog flow-dialog" role="dialog" aria-modal="true" aria-label="批量重筛">
        <h2>批量重筛 · 置信度 0.5</h2>
        <template v-if="result">
          <p role="status">已排队 {{ result.queued.length }} 段，跳过 {{ Object.keys(result.skipped).length }} 段。可在视频列表查看进度。</p>
          <div v-if="Object.keys(result.skipped).length" class="flow-pick-list">
            <p v-for="(reason, id) in result.skipped" :key="id">{{ id }} · {{ reason }}</p>
          </div>
        </template>
        <template v-else>
          <p class="review-note">优先使用已有分数，只在没有有效检测结果时重新检测。“挑”只显示最高分 ≥ 0.5 的目标。仅列出未开始查漏、挑选或判定的视频，跳过本机草稿和已重筛视频。检测失败时保留原候选。</p>
          <input v-model="query" :disabled="busy" class="input" placeholder="搜索文件夹或视频名" aria-label="搜索文件夹或视频名" />
          <label class="flow-pick"><input type="checkbox" :disabled="busy || !visible.length" :checked="all" @change="toggleAll" />全选搜索结果（{{ visible.length }} 段）</label>
          <div class="flow-pick-list">
            <label v-for="item in visible" :key="item.mediaId" class="flow-pick">
              <input v-model="selected" type="checkbox" :value="item.mediaId" :disabled="busy" />
              <span>{{ item.folderPath ? item.folderPath + '/' : '' }}{{ item.videoName }}
                <small v-if="item.task?.rescreen && item.task.status === 'failed'" class="block text-[var(--danger)]">{{ item.task.message }}</small>
              </span>
              <em>{{ item.progress?.detector === 'failed' ? '上次检测失败' : item.progress?.targets + ' 个目标' }}</em>
            </label>
            <p v-if="!visible.length" class="sidebar-empty">没有符合条件的视频</p>
          </div>
          <p v-if="chosen.length > 500" class="review-note">每批最多 500 段，请缩小选择范围。</p>
          <p v-if="error" role="alert" class="text-[var(--danger)]">{{ error }}</p>
        </template>
        <div class="mt-4 flex justify-end gap-3">
          <button class="btn-secondary" :disabled="busy" @click="emit('close')">{{ result ? '完成' : '取消' }}</button>
          <button v-if="!result" class="btn-primary" :disabled="busy || !chosen.length || chosen.length > 500" @click="submit">{{ busy ? '提交中…' : '重筛 ' + chosen.length + ' 段' }}</button>
        </div>
      </section>
    </div>
  </Teleport>
</template>
