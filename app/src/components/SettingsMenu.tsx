import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from 'react'
import Icon from './Icon'

export interface SettingsMenuItem {
  id: string
  label: string
  icon: string
  keywords?: string[]
}

export interface SettingsMenuSection {
  heading: string
  items: SettingsMenuItem[]
}

interface SettingsMenuProps {
  sections: SettingsMenuSection[]
  active: string
  onChange: (id: string) => void
  children: ReactNode
}

function itemMatchesQuery(sectionHeading: string, item: SettingsMenuItem, tokens: string[]): boolean {
  if (tokens.length === 0) return true
  const haystack = [sectionHeading, item.label, ...(item.keywords ?? [])].join(' ').toLowerCase()
  return tokens.every((token) => haystack.includes(token))
}

/**
 * Settings as a menu on the left with one group showing at a time.
 *
 * The menu needs room next to the content, and chat can take a third of the
 * window, so this switches on the space it really has (a container query), not
 * on the size of the window. In a narrow space the menu becomes a dropdown.
 */
export default function SettingsMenu({ sections, active, onChange, children }: SettingsMenuProps) {
  const [query, setQuery] = useState('')
  const [highlightedIndex, setHighlightedIndex] = useState(0)
  const searchInputRef = useRef<HTMLInputElement>(null)

  const trimmedQuery = query.trim().toLowerCase()
  const hasQuery = trimmedQuery.length > 0

  const filteredSections = useMemo(() => {
    if (!hasQuery) return sections
    const tokens = trimmedQuery.split(/\s+/).filter(Boolean)
    return sections
      .map((section) => ({
        ...section,
        items: section.items.filter((item) => itemMatchesQuery(section.heading, item, tokens)),
      }))
      .filter((section) => section.items.length > 0)
  }, [sections, trimmedQuery, hasQuery])

  const flatMatches = useMemo(
    () => filteredSections.flatMap((section) => section.items),
    [filteredSections],
  )

  useEffect(() => {
    setHighlightedIndex(0)
  }, [trimmedQuery])

  const clearSearch = () => {
    setQuery('')
    setHighlightedIndex(0)
    searchInputRef.current?.focus()
  }

  const handleSearchKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Escape') {
      if (query.length > 0) {
        e.preventDefault()
        clearSearch()
      }
      return
    }
    if (e.key === 'ArrowDown' && flatMatches.length > 0) {
      e.preventDefault()
      setHighlightedIndex((prev) => (prev + 1) % flatMatches.length)
      return
    }
    if (e.key === 'ArrowUp' && flatMatches.length > 0) {
      e.preventDefault()
      setHighlightedIndex((prev) => (prev - 1 + flatMatches.length) % flatMatches.length)
      return
    }
    if (e.key === 'Enter' && flatMatches.length > 0) {
      e.preventDefault()
      const target = flatMatches[Math.min(highlightedIndex, flatMatches.length - 1)]
      if (target) {
        onChange(target.id)
      }
    }
  }

  const activeInMatches = flatMatches.some((item) => item.id === active)
  // Nothing is picked until the person picks it. A list that already shows the
  // first match would not notice when they choose that one.
  const selectValue = activeInMatches ? active : ''
  const highlightedId = hasQuery ? flatMatches[Math.min(highlightedIndex, Math.max(flatMatches.length - 1, 0))]?.id : null

  return (
    <div className="@container">
      <div className="flex flex-col gap-5 @2xl:flex-row @2xl:items-start @2xl:gap-8">
        <div className="w-full shrink-0 space-y-4 @2xl:sticky @2xl:top-20 @2xl:w-52">
          <div className="relative">
            <span
              aria-hidden="true"
              className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 flex text-slate-400 dark:text-slate-500"
            >
              <Icon name="search" size={16} />
            </span>
            <input
              ref={searchInputRef}
              type="text"
              role="searchbox"
              aria-label="Search settings"
              data-testid="settings-search-input"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={handleSearchKeyDown}
              placeholder="Search settings..."
              className="w-full rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800/90 pl-8 pr-8 py-2 text-sm text-slate-900 dark:text-slate-100 placeholder:text-slate-400 dark:placeholder:text-slate-500 focus:outline-none focus:border-blue-500 dark:focus:border-blue-400 transition-colors"
            />
            {query.length > 0 && (
              <button
                type="button"
                aria-label="Clear search query"
                onClick={clearSearch}
                className="absolute right-2 top-1/2 -translate-y-1/2 flex rounded p-0.5 text-slate-400 hover:text-slate-700 dark:text-slate-500 dark:hover:text-slate-200 transition-colors"
              >
                <Icon name="close" size={15} />
              </button>
            )}
          </div>

          {hasQuery && flatMatches.length === 0 ? (
            <div
              data-testid="settings-search-empty"
              className="rounded-lg border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-900/60 px-3 py-4 text-center"
            >
              <p className="text-sm font-medium text-slate-700 dark:text-slate-300">No matching settings</p>
              <button
                type="button"
                onClick={clearSearch}
                data-testid="settings-search-clear"
                className="mt-2 inline-flex items-center rounded-md border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 px-2.5 py-1 text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-700 transition-colors"
              >
                Clear search
              </button>
            </div>
          ) : (
            <>
              <label className="block @2xl:hidden">
                <span className="sr-only">Settings section</span>
                <select
                  value={selectValue}
                  onChange={(e) => { if (e.target.value) onChange(e.target.value) }}
                  data-testid="settings-menu-select"
                  className="w-full min-h-[44px] rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 px-3 py-2 text-sm text-slate-900 dark:text-white focus:outline-none focus:border-blue-500"
                >
                  {!activeInMatches && (
                    <option value="" disabled>
                      {flatMatches.length === 1 ? '1 match. Choose it here' : `${flatMatches.length} matches. Choose one`}
                    </option>
                  )}
                  {filteredSections.map((section) => (
                    <optgroup key={section.heading} label={section.heading}>
                      {section.items.map((item) => (
                        <option key={item.id} value={item.id}>
                          {item.label}
                        </option>
                      ))}
                    </optgroup>
                  ))}
                </select>
              </label>

              <nav
                aria-label="Settings"
                data-testid="settings-menu"
                className="hidden space-y-5 @2xl:block"
              >
                {filteredSections.map((section) => (
                  <div key={section.heading}>
                    <p className="mb-1.5 px-3 text-xs font-semibold text-slate-500 dark:text-slate-400">{section.heading}</p>
                    <ul className="space-y-0.5">
                      {section.items.map((item) => {
                        const selected = item.id === active
                        const highlighted = item.id === highlightedId && !selected
                        return (
                          <li key={item.id}>
                            <button
                              type="button"
                              data-section={item.id}
                              aria-current={selected ? 'page' : undefined}
                              onClick={() => onChange(item.id)}
                              className={`flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-left text-sm transition-colors ${
                                selected
                                  ? 'bg-blue-600/10 font-medium text-blue-700 dark:bg-blue-500/15 dark:text-blue-300'
                                  : highlighted
                                    ? 'bg-slate-100 text-slate-900 dark:bg-slate-800 dark:text-white'
                                    : 'text-slate-600 hover:bg-slate-100 hover:text-slate-900 dark:text-slate-300 dark:hover:bg-slate-800 dark:hover:text-white'
                              }`}
                            >
                              <span aria-hidden="true" className="flex shrink-0">
                                <Icon name={item.icon} size={18} />
                              </span>
                              {item.label}
                            </button>
                          </li>
                        )
                      })}
                    </ul>
                  </div>
                ))}
              </nav>
            </>
          )}
        </div>

        <div className="min-w-0 max-w-3xl flex-1">{children}</div>
      </div>
    </div>
  )
}

/** One menu entry's content. It stays mounted while hidden so unsaved edits survive. */
export function SettingsGroup({ id, active, children }: { id: string; active: string; children: ReactNode }) {
  return (
    <div data-settings-group={id} className={id === active ? 'space-y-5' : 'hidden'}>
      {children}
    </div>
  )
}
