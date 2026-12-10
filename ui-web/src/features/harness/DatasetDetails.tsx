import { useEffect, useState } from 'react'

import { t } from '../../i18n/t'

const msg = (key: string, args?: Record<string, unknown>) => t('gui.harness.' + key, args)
const size = (n: number) => n < 1024 ? n + ' B' : n < 1048576 ? Math.ceil(n / 1024) + ' KiB' : (n / 1048576).toFixed(1) + ' MiB'

/** Count logical records including the first row. Quoted fields can span lines. */
function separatedRows(input: string, delimiter: string) {
  let rows = 0, quoted = false, start = true, closed = false, content = false
  for (let i = 0; i < input.length; i++) {
    const c = input[i]
    if (quoted) {
      if (c === '"' && input[i + 1] === '"') i++
      else if (c === '"') { quoted = false; closed = true }
    } else if (c === '\r' || c === '\n') {
      if (c === '\r' && input[i + 1] === '\n') i++
      rows += Number(content); content = false; start = true; closed = false
    } else if (c === delimiter) {
      start = true; closed = false; content = true
    } else {
      if (closed || (c === '"' && !start)) return undefined
      quoted = c === '"'; start = false; content = true
    }
  }
  return quoted ? undefined : rows + Number(content)
}

export async function inspectFile(file: File) {
  const ext = file.name.split('.').pop()?.toLowerCase()
  if (file.size > 2 * 1024 * 1024 || !['csv', 'tsv', 'json', 'jsonl', 'ndjson'].includes(ext ?? '')) return
  try {
    const input = new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer())
    if (ext === 'json') {
      const value = JSON.parse(input)
      if (Array.isArray(value)) return { key: 'records', n: value.length }
      for (const key of ['questions', 'tasks']) {
        if (Array.isArray(value?.[key])) return { key: 'task_entries', n: value[key].length }
      }
    } else if (ext === 'csv' || ext === 'tsv') {
      const n = separatedRows(input, ext === 'csv' ? ',' : '\t')
      if (n !== undefined) return { key: 'table_records', n }
    } else {
      const lines = input.split(/\r?\n/).filter(line => line.trim())
      for (const line of lines) JSON.parse(line)
      return { key: 'records', n: lines.length }
    }
  } catch { /* Unknown structure still permits generation from the original bytes. */ }
}

export function DatasetDetails({ files }: { files: File[] }) {
  const [rows, setRows] = useState<Awaited<ReturnType<typeof inspectFile>>[]>([])
  useEffect(() => {
    let live = true
    setRows([])
    void (async () => {
      const details = []
      for (const file of files) {
        if (!live) return
        details.push(await inspectFile(file))
      }
      if (live) setRows(details)
    })()
    return () => { live = false }
  }, [files])
  if (!files.length) return null
  return <div className="harness-preview"><strong>{msg('source_size', { n: files.length, size: size(files.reduce((n, f) => n + f.size, 0)) })}</strong>
    <ul>{files.map((file, i) => <li key={i}>{file.name} · {size(file.size)} · {rows[i] ? msg(rows[i].key, { n: rows[i].n }) : msg(rows.length ? 'unknown_count' : 'inspecting')}</li>)}</ul>
  </div>
}
