export interface FolderVideo {
  id: string
  folderPath?: string
  eligible: boolean
}

export function inExportFolders(path: string | undefined, folders: readonly string[]) {
  const actual = path || ''
  return folders.some(folder => folder === '' ? actual === '' : actual === folder || actual.startsWith(folder + '/'))
}

export function folderExportIds(videos: readonly FolderVideo[], folders: readonly string[]) {
  return [...new Set(videos.filter(video => video.eligible && inExportFolders(video.folderPath, folders)).map(video => video.id))]
}

export function exportFolders(videos: readonly FolderVideo[]) {
  const groups = new Map<string, { path: string; total: number; eligible: number }>()
  for (const video of videos) {
    const parts = (video.folderPath || '').split('/').filter(Boolean)
    const paths = parts.length ? parts.map((_, index) => parts.slice(0, index + 1).join('/')) : ['']
    for (const path of paths) {
      const row = groups.get(path) || { path, total: 0, eligible: 0 }
      row.total++
      if (video.eligible) row.eligible++
      groups.set(path, row)
    }
  }
  return [...groups.values()].sort((a, b) => a.path.localeCompare(b.path, 'zh-CN', { numeric: true }))
}
