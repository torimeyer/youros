interface Props {
  diff: string
}

export default function InlineDiff({ diff }: Props) {
  const lines = diff.split('\n')
  return (
    <div className="overflow-x-auto bg-white dark:bg-slate-900 font-mono text-xs leading-5" data-testid="inline-diff">
      {lines.map((line, i) => {
        let cls = 'px-3 whitespace-pre text-slate-700 dark:text-slate-300'
        if (line.startsWith('+') && !line.startsWith('+++')) {
          cls = 'px-3 whitespace-pre bg-green-100/80 dark:bg-green-950/60 text-green-900 dark:text-green-200'
        } else if (line.startsWith('-') && !line.startsWith('---')) {
          cls = 'px-3 whitespace-pre bg-red-100/80 dark:bg-red-950/60 text-red-900 dark:text-red-200'
        } else if (line.startsWith('@@')) {
          cls = 'px-3 whitespace-pre bg-blue-50 dark:bg-blue-950/40 text-blue-800 dark:text-blue-300'
        }
        return (
          <div key={i} className={cls}>{line || ' '}</div>
        )
      })}
    </div>
  )
}
