import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import ts from 'typescript'

const source = readFileSync(new URL('../src/annotation/exportFolders.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } })
const { exportFolders, folderExportIds } = await import('data:text/javascript,' + encodeURIComponent(outputText))

const videos = [
  { id: 'a', folderPath: '批次1', eligible: true },
  { id: 'b', folderPath: '批次1/样本A', eligible: true },
  { id: 'c', folderPath: '批次1/样本A', eligible: false },
  { id: 'd', folderPath: '批次10', eligible: true },
  { id: 'e', eligible: true },
]

test('selecting parent and child includes approved descendants only once', () => {
  assert.deepEqual(folderExportIds(videos, ['批次1', '批次1/样本A']), ['a', 'b'])
  assert.deepEqual(folderExportIds(videos, ['批次1/样本A', '批次10']), ['b', 'd'])
  assert.deepEqual(folderExportIds(videos, ['']), ['e'])
  assert.deepEqual(folderExportIds(videos, []), [])
})

test('folder counts cover nested, unfinished and unfiled videos', () => {
  assert.deepEqual(exportFolders(videos), [
    { path: '', total: 1, eligible: 1 },
    { path: '批次1', total: 3, eligible: 2 },
    { path: '批次1/样本A', total: 2, eligible: 1 },
    { path: '批次10', total: 1, eligible: 1 },
  ])
})
