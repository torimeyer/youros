import { Fragment, type ReactNode } from 'react'
import PageShell from '../components/PageShell'
import { isNativeIos } from '../lib/serverOrigin'
import { openExternalUrl } from '../lib/nativeBridge'
// Root PRIVACY.md is the single source of truth. It is inlined at build time,
// so this page can never drift from the document (PrivacyPolicy.test.tsx
// verifies every heading in PRIVACY.md renders here).
import privacyMd from '../../../PRIVACY.md?raw'

const CODE_INLINE =
  'text-slate-700 dark:text-slate-300 bg-slate-100 dark:bg-slate-800 px-1 rounded'

type Block =
  | { kind: 'h1' | 'h2' | 'h3'; text: string }
  | { kind: 'hr' }
  | { kind: 'p'; text: string }
  | { kind: 'ul'; items: string[] }
  | { kind: 'code'; text: string }
  | { kind: 'table'; header: string[]; rows: string[][] }

function parseBlocks(md: string): Block[] {
  const blocks: Block[] = []
  const lines = md.split('\n')
  let i = 0

  while (i < lines.length) {
    const line = lines[i]
    const trimmed = line.trim()

    if (!trimmed) {
      i += 1
      continue
    }

    if (line.trimStart().startsWith('```')) {
      const code: string[] = []
      i += 1
      while (i < lines.length && !lines[i].trimStart().startsWith('```')) {
        code.push(lines[i])
        i += 1
      }
      i += 1 // skip closing fence
      blocks.push({ kind: 'code', text: code.join('\n') })
      continue
    }

    if (line.startsWith('|')) {
      const tableRows: string[][] = []
      while (i < lines.length && lines[i].startsWith('|')) {
        const cells = lines[i]
          .split('|')
          .slice(1, -1)
          .map((cell) => cell.trim())
        // Skip the |---|---| separator row.
        if (!cells.every((cell) => /^:?-{3,}:?$/.test(cell))) {
          tableRows.push(cells)
        }
        i += 1
      }
      const [header = [], ...rows] = tableRows
      blocks.push({ kind: 'table', header, rows })
      continue
    }

    if (/^(?:-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      blocks.push({ kind: 'hr' })
      i += 1
      continue
    }

    if (line.startsWith('### ')) {
      blocks.push({ kind: 'h3', text: line.slice(4).trim() })
      i += 1
      continue
    }

    if (line.startsWith('## ')) {
      blocks.push({ kind: 'h2', text: line.slice(3).trim() })
      i += 1
      continue
    }

    if (line.startsWith('# ')) {
      blocks.push({ kind: 'h1', text: line.slice(2).trim() })
      i += 1
      continue
    }

    if (/^[-*] /.test(line)) {
      const items: string[] = []
      while (i < lines.length && /^[-*] /.test(lines[i])) {
        items.push(lines[i].slice(2).trim())
        i += 1
      }
      blocks.push({ kind: 'ul', items })
      continue
    }

    const paraLines: string[] = []
    while (
      i < lines.length &&
      lines[i].trim() !== '' &&
      !lines[i].trimStart().startsWith('```') &&
      !lines[i].startsWith('|') &&
      !/^#{1,3} /.test(lines[i]) &&
      !/^[-*] /.test(lines[i]) &&
      !/^(?:-{3,}|\*{3,}|_{3,})$/.test(lines[i].trim())
    ) {
      paraLines.push(lines[i].trim())
      i += 1
    }
    if (paraLines.length > 0) {
      blocks.push({ kind: 'p', text: paraLines.join(' ') })
    }
  }

  return blocks
}

// Lightweight inline markdown renderer for code spans, bold, italic, and links.
function renderInline(text: string): ReactNode[] {
  const nodes: ReactNode[] = []
  const tokenRe = /`([^`]+)`|\*\*([^*]+)\*\*|\*([^*]+)\*|\[([^\]]+)\]\(([^)]+)\)/g
  let lastIndex = 0
  let match: RegExpExecArray | null
  let key = 0

  while ((match = tokenRe.exec(text)) !== null) {
    if (match.index > lastIndex) {
      nodes.push(<Fragment key={key++}>{text.slice(lastIndex, match.index)}</Fragment>)
    }
    if (match[1] !== undefined) {
      nodes.push(
        <code key={key++} className={CODE_INLINE}>
          {match[1]}
        </code>
      )
    } else if (match[2] !== undefined) {
      nodes.push(
        <strong key={key++} className="font-semibold text-slate-700 dark:text-slate-300">
          {renderInline(match[2])}
        </strong>
      )
    } else if (match[3] !== undefined) {
      nodes.push(
        <em key={key++} className="text-slate-500 dark:text-slate-500">
          {renderInline(match[3])}
        </em>
      )
    } else if (match[4] !== undefined && match[5] !== undefined) {
      const href = match[5]
      const isHttp = /^https?:\/\//i.test(href)
      nodes.push(
        <a
          key={key++}
          href={href}
          target={isHttp ? '_blank' : undefined}
          rel={isHttp ? 'noreferrer' : undefined}
          onClick={(e) => {
            if (isHttp && isNativeIos()) {
              e.preventDefault()
              void openExternalUrl(href)
            }
          }}
          className="underline text-slate-700 dark:text-slate-300"
        >
          {renderInline(match[4])}
        </a>
      )
    }
    lastIndex = match.index + match[0].length
  }

  if (lastIndex < text.length) {
    nodes.push(<Fragment key={key++}>{text.slice(lastIndex)}</Fragment>)
  }

  return nodes
}

function MarkdownTable({ header, rows }: { header: string[]; rows: string[][] }) {
  return (
    <div className="overflow-x-auto mb-3">
      <table className="w-full text-sm text-left border border-slate-200 dark:border-slate-800 rounded-lg">
        <thead>
          <tr className="border-b border-slate-200 dark:border-slate-800">
            {header.map((cell, i) => (
              <th key={i} className="px-3 py-2 font-semibold text-slate-900 dark:text-slate-100">
                {renderInline(cell)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, r) => (
            <tr
              key={r}
              className="border-b border-slate-100 dark:border-slate-800/60 last:border-0"
            >
              {row.map((cell, c) => (
                <td key={c} className="px-3 py-2 text-slate-600 dark:text-slate-400 align-top">
                  {renderInline(cell)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

const PRIVACY_BLOCKS = parseBlocks(privacyMd)

export default function PrivacyPolicy() {
  return (
    <PageShell title="Privacy">
      <article className="pt-24 pb-16 px-8" data-testid="privacy-content">
        {PRIVACY_BLOCKS.map((block, i) => {
          switch (block.kind) {
            case 'h1':
              return (
                <h1 key={i} className="text-2xl font-semibold text-slate-900 dark:text-slate-100 mb-3">
                  {renderInline(block.text)}
                </h1>
              )
            case 'h2':
              return (
                <h2 key={i} className="text-lg font-semibold text-slate-900 dark:text-slate-100 mt-8 mb-3">
                  {renderInline(block.text)}
                </h2>
              )
            case 'h3':
              return (
                <h3 key={i} className="text-base font-semibold text-slate-900 dark:text-slate-100 mt-6 mb-2">
                  {renderInline(block.text)}
                </h3>
              )
            case 'hr':
              return <hr key={i} className="border-slate-200 dark:border-slate-800 my-8" />
            case 'p':
              return (
                <p key={i} className="text-sm text-slate-600 dark:text-slate-400 leading-relaxed mb-3">
                  {renderInline(block.text)}
                </p>
              )
            case 'ul':
              return (
                <ul
                  key={i}
                  className="text-sm text-slate-600 dark:text-slate-400 space-y-2 list-disc list-inside mb-3"
                >
                  {block.items.map((item, j) => (
                    <li key={j}>{renderInline(item)}</li>
                  ))}
                </ul>
              )
            case 'code':
              return (
                <pre
                  key={i}
                  className="text-xs font-mono bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300 rounded-lg p-4 overflow-x-auto mb-3"
                >
                  {block.text}
                </pre>
              )
            case 'table':
              return <MarkdownTable key={i} header={block.header} rows={block.rows} />
          }
        })}
      </article>
    </PageShell>
  )
}
