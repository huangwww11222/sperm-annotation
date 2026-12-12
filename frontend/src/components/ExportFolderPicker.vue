<script setup lang="ts">
import { computed } from 'vue'
import { exportFolders, type FolderVideo } from '../annotation/exportFolders'

const props = defineProps<{ videos: FolderVideo[]; disabled?: boolean }>()
const selected = defineModel<string[]>({ required: true })
const rows = computed(() => exportFolders(props.videos))
</script>

<template>
  <section class="export-folders" aria-label="选择文件夹" data-testid="export-folder-picker">
    <label v-for="row in rows" :key="row.path" class="export-folder-row">
      <input v-model="selected" type="checkbox" :value="row.path" :disabled="disabled || !row.eligible" />
      <span>{{ row.path || '未分类' }}</span>
      <small>{{ row.eligible }} / {{ row.total }} 段可导出</small>
    </label>
    <p v-if="!rows.length" class="review-note">没有可选择的文件夹。</p>
  </section>
</template>

<style scoped>
.export-folders { max-height: 230px; overflow: auto; padding: 4px 8px; border: 1px solid var(--line); border-radius: var(--radius-sm); }
.export-folder-row { display: flex; align-items: center; gap: 8px; min-height: 30px; }
.export-folder-row span { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.export-folder-row small { color: var(--muted); white-space: nowrap; }
</style>
