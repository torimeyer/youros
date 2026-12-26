import { useState, useEffect, useCallback, useRef } from 'react'
import { formatDate } from '../lib/time'
import { useParams, useNavigate } from 'react-router-dom'
import Icon from '../components/Icon'
import PageShell from '../components/PageShell'
import AtlassianConnect from '../components/AtlassianConnect'
import { ConnectCard, LoadingState, EmptyState, ErrorBanner } from '../components/ui'
import { api } from '../lib/api'

interface AtlassianStatus {
  connected: boolean
  email: string
  site: string
  jira_url?: string
  confluence_url?: string
}

interface ConfluencePage {
  id: string
  title: string
  space_id: string
  updated: string
  url: string
}

interface ConfluencePageDetail extends ConfluencePage {
  body_html: string
  created: string
}



export default function Confluence() {
  const { pageId } = useParams<{ pageId?: string }>()
  const navigate = useNavigate()

  const [status, setStatus] = useState<AtlassianStatus | null>(null)
  const [pages, setPages] = useState<ConfluencePage[]>([])
  const [detail, setDetail] = useState<ConfluencePageDetail | null>(null)
  const [loading, setLoading] = useState(true)
  const [detailLoading, setDetailLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const detailSeqRef = useRef(0)

  const fetchStatus = useCallback(async () => {
    try {
      const res = await api.get<AtlassianStatus>('/atlassian/status')
      setStatus(res)
      return res
    } catch {
      setStatus({ connected: false, email: '', site: '' })
      return null
    }
  }, [])

  const fetchPages = useCallback(async () => {
    try {
      const res = await api.get<{ pages: ConfluencePage[] }>('/atlassian/confluence/pages')
      setPages(res.pages || [])
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to load pages')
    }
  }, [])

  const fetchDetail = useCallback(async (id: string) => {
    const seq = ++detailSeqRef.current
    setDetail(null)
    setDetailLoading(true)
    setError(null)
    try {
      const res = await api.get<ConfluencePageDetail>(`/atlassian/confluence/page/${id}`)
      if (seq !== detailSeqRef.current) return
      setDetail(res)
    } catch (err: unknown) {
      if (seq !== detailSeqRef.current) return
      setError(err instanceof Error ? err.message : 'Failed to load page')
    } finally {
      if (seq === detailSeqRef.current) {
        setDetailLoading(false)
      }
    }
  }, [])

  useEffect(() => {
    if (!pageId) {
      detailSeqRef.current += 1
      setDetail(null)
      setDetailLoading(false)
      setError(null)
    }
    ;(async () => {
      if (!status) {
        setLoading(true)
      }
      const s = await fetchStatus()
      if (s?.connected) {
        if (pageId) {
          setLoading(false)
          await fetchDetail(pageId)
          return
        }
        await fetchPages()
      }
      setLoading(false)
    })()
  }, [pageId, fetchStatus, fetchPages, fetchDetail])

  const handleConnected = useCallback(async () => {
    const s = await fetchStatus()
    if (s?.connected) {
      if (pageId) {
        await fetchDetail(pageId)
      } else {
        await fetchPages()
      }
    }
  }, [pageId, fetchStatus, fetchDetail, fetchPages])

  const handleDisconnect = async () => {
    try {
      await api.delete('/atlassian/disconnect')
      setStatus({ connected: false, email: '', site: '' })
      setPages([])
      setDetail(null)
    } catch {
      // ignore
    }
  }

  const cardClass = 'bg-white/40 dark:bg-slate-900/40 border border-slate-200 dark:border-slate-800 p-4 rounded-xl'

  if (loading) {
    return (
      <PageShell title="Confluence" data-testid="confluence-page">
        <LoadingState variant="spinner" />
      </PageShell>
    )
  }

  if (!status?.connected) {
    return (
      <PageShell title="Confluence" data-testid="confluence-page">
        <ConnectCard
            icon="menu_book"
            accentColor="#94a3b8"
            title="Connect Confluence"
            description="See your recently-updated Confluence pages inside yourOS. You need an Atlassian API token."
            primaryAction={
              <AtlassianConnect
                product="confluence"
                variant="card"
                returnTo="/confluence"
                onConnected={handleConnected}
              />
            }
          />
      </PageShell>
    )
  }

  // Detail view
  if (pageId) {
    return (
      <PageShell title="Confluence" data-testid="confluence-page">
        <button
            onClick={() => navigate('/confluence')}
            className="flex items-center gap-1.5 text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white text-sm mb-4 transition-colors"
          >
            <Icon name="arrow_back" size={16} />
            Back to pages
          </button>

          {error && (
            <div className="mb-4">
              <ErrorBanner message={error} />
            </div>
          )}

          {detailLoading && <LoadingState variant="spinner" />}

          {detail && !detailLoading && (
            <div className={cardClass}>
              <div className="flex items-start justify-between gap-3 mb-4">
                <h1 className="text-lg font-semibold">{detail.title}</h1>
                <a
                  href={detail.url}
                  target="_blank"
                  rel="noreferrer"
                  className="shrink-0 p-1.5 rounded-lg hover:bg-slate-200 dark:hover:bg-slate-700 transition-colors"
                  title="Open in Confluence"
                  aria-label="Open in Confluence"
                >
                  <Icon name="open_in_new" size={16} className="text-slate-600 dark:text-slate-400" />
                </a>
              </div>

              <div className="flex items-center gap-4 text-xs text-slate-500 mb-6">
                {detail.updated && <span>Updated {formatDate(detail.updated)}</span>}
              </div>

              {detail.body_html ? (
                <div
                  className="prose prose-invert prose-sm max-w-none text-slate-700 dark:text-slate-300"
                  dangerouslySetInnerHTML={{ __html: detail.body_html }}
                />
              ) : (
                <EmptyState icon="article" title="No content" />
              )}
            </div>
          )}
      </PageShell>
    )
  }

  // List view
  return (
    <PageShell title="Confluence" data-testid="confluence-page">
      <div className="flex flex-wrap items-center justify-between gap-3 mb-6">
          <div>
            <div className="flex items-center gap-3">
              <h1 className="text-xl sm:text-2xl font-bold">Confluence</h1>
              {status.site && (
                <span className="px-2 py-0.5 bg-slate-500/20 text-slate-700 dark:text-slate-300 text-sm font-mono rounded-full">
                  {status.site}
                </span>
              )}
            </div>
            {(status.jira_url || status.confluence_url) && (
              <div className="flex gap-4 mt-1">
                {status.jira_url && (
                  <span className="text-xs text-slate-500" data-testid="confluence-jira-url">{status.jira_url}</span>
                )}
                {status.confluence_url && (
                  <span className="text-xs text-slate-500" data-testid="confluence-confluence-url">{status.confluence_url}</span>
                )}
              </div>
            )}
          </div>
          <button
            onClick={handleDisconnect}
            className="flex items-center gap-1.5 px-3 py-1.5 bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 rounded-lg text-sm transition-colors text-slate-600 dark:text-slate-400"
          >
            <Icon name="link_off" size={16} />
            Disconnect
          </button>
        </div>

        {error && (
          <div className="mb-4">
            <ErrorBanner message={error} action={{ label: 'Retry', onClick: fetchPages }} />
          </div>
        )}

        <div className={cardClass}>
          <div className="flex items-center gap-2 mb-4">
            <Icon name="menu_book" className="text-blue-600 dark:text-blue-400" size={18} />
            <h2 className="text-base font-semibold">Recent Pages</h2>
            <span className="text-xs text-slate-500">{pages.length}</span>
          </div>

          {pages.length === 0 ? (
            <EmptyState icon="article" title="No recent pages" />
          ) : (
            <div className="divide-y divide-slate-200/60 dark:divide-slate-800/60">
              {pages.map((page) => (
                <button
                  key={page.id}
                  data-testid={`confluence-row-${page.id}`}
                  onClick={() => navigate(`/confluence/${page.id}`)}
                  className="w-full text-left py-3 px-2 hover:bg-slate-100 dark:hover:bg-slate-800/30 rounded-lg transition-colors"
                >
                  <div className="flex items-center gap-2">
                    <Icon name="article" size={14} className="text-slate-500 shrink-0" />
                    <span className="flex-1 text-sm font-medium text-slate-900 dark:text-white truncate">
                      {page.title}
                    </span>
                    <span className="text-xs text-slate-500 shrink-0">{formatDate(page.updated)}</span>
                  </div>
                </button>
              ))}
            </div>
          )}
        </div>
    </PageShell>
  )
}
