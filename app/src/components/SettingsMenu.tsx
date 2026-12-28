import type { ReactNode } from 'react'
import Icon from './Icon'

export interface SettingsMenuItem {
  id: string
  label: string
  icon: string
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

/**
 * Settings as a menu on the left with one group showing at a time.
 *
 * The menu needs room next to the content, and chat can take a third of the
 * window, so this switches on the space it really has (a container query), not
 * on the size of the window. In a narrow space the menu becomes a dropdown.
 */
export default function SettingsMenu({ sections, active, onChange, children }: SettingsMenuProps) {
  return (
    <div className="@container">
      <div className="flex flex-col gap-5 @2xl:flex-row @2xl:items-start @2xl:gap-8">
        <label className="block @2xl:hidden">
          <span className="sr-only">Settings section</span>
          <select
            value={active}
            onChange={(e) => onChange(e.target.value)}
            data-testid="settings-menu-select"
            className="w-full min-h-[44px] rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 px-3 py-2 text-sm text-slate-900 dark:text-white focus:outline-none focus:border-blue-500"
          >
            {sections.map((section) => (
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
          className="hidden w-52 shrink-0 space-y-5 @2xl:sticky @2xl:top-20 @2xl:block"
        >
          {sections.map((section) => (
            <div key={section.heading}>
              <p className="mb-1.5 px-3 text-xs font-semibold text-slate-500 dark:text-slate-400">{section.heading}</p>
              <ul className="space-y-0.5">
                {section.items.map((item) => {
                  const selected = item.id === active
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
