import { useEffect } from 'react'
import PageShell from '../components/PageShell'
import { PageHeader, PageExplainer, EmptyState, Card } from '../components/ui'
import releaseNotes from '../data/releaseNotes'
import { useAppStore } from '../stores/app'

export default function Releases() {
  const setWhatsNewLastSeen = useAppStore((s) => s.setWhatsNewLastSeen)

  // Mark everything as seen the moment the page mounts. This mirrors the
  // old drawer behavior so the sidebar badge clears once the user has
  // actually looked at the release notes.
  useEffect(() => {
    if (releaseNotes.length > 0) {
      setWhatsNewLastSeen(releaseNotes[0].date)
    }
  }, [setWhatsNewLastSeen])

  return (
    <PageShell title="What's New">
      <PageHeader title="What's New in yourOS" icon="new_releases" />
      <PageExplainer
        description="Everything that has shipped recently, in plain language."
        className="mb-8"
      />

      {releaseNotes.length === 0 && (
        <EmptyState
          icon="new_releases"
          title="No release notes yet"
          description="Check back soon."
        />
      )}

      <div className="space-y-12">
        {releaseNotes.map((group) => (
          <section key={group.date} data-testid={`release-group-${group.date}`}>
            <h2 className="text-sm font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wide mb-4">
              {group.label}
            </h2>
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
              {group.entries.map((entry) => (
                <Card key={entry.title} padding="md">
                  <p className="text-base font-semibold text-slate-900 dark:text-white mb-2">
                    {entry.title}
                  </p>
                  <p className="text-sm text-slate-600 dark:text-slate-400 leading-relaxed">
                    {entry.description}
                  </p>
                </Card>
              ))}
            </div>
          </section>
        ))}
      </div>
    </PageShell>
  )
}
