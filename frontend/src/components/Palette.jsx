import React, { useEffect, useMemo, useRef, useState } from 'react'
import { cx } from './ui.jsx'

/**
 * Command palette.
 *
 * A screen can hold a few dozen runs and a few hundred compounds. Reaching
 * any of them by pointing means opening a menu, scrolling, and knowing
 * where the thing lives. Typing its name is faster and needs no map of the
 * interface, which matters most for the people who use this daily.
 *
 * Deliberately not fuzzy. A subsequence matcher ranks "ERL" and
 * "E-something R-something L-something" alike, which for compound names --
 * where erlotinib, erlotinib [protomer 1/2] and a REF-ERL control all
 * exist -- produces confident nonsense. This matches on substrings and
 * word starts only, so what comes back is explainable by looking at it.
 */

function score(text, query) {
  const haystack = text.toLowerCase()
  const needle = query.toLowerCase()
  if (!needle) return 0
  const at = haystack.indexOf(needle)
  if (at < 0) return -1
  if (at === 0) return 100 - haystack.length * 0.01
  // A match at a word boundary is what someone meant more often than one
  // buried mid-token: "tin" should find "tinib" before "erlotinib".
  const boundary = at > 0 && /[\s\-_[\]/.]/.test(haystack[at - 1])
  return (boundary ? 70 : 40) - at * 0.1 - haystack.length * 0.01
}

const GROUP_ORDER = ['Go to', 'Runs', 'Compounds', 'Actions', 'View']

export default function Palette({ open, onClose, items }) {
  const [query, setQuery] = useState('')
  const [active, setActive] = useState(0)
  const inputRef = useRef(null)
  const listRef = useRef(null)

  useEffect(() => {
    if (open) {
      setQuery('')
      setActive(0)
      // Focus after the entry animation starts, or the caret lands in a
      // box that is still moving.
      const id = window.setTimeout(() => inputRef.current?.focus(), 20)
      return () => window.clearTimeout(id)
    }
    return undefined
  }, [open])

  const matched = useMemo(() => {
    const scored = []
    for (const item of items) {
      if (item.disabled) continue
      const best = Math.max(
        score(item.label, query),
        item.keywords ? score(item.keywords, query) - 10 : -1,
      )
      if (best < 0) continue
      scored.push({ item, best })
    }
    scored.sort((a, b) => {
      if (b.best !== a.best) return b.best - a.best
      const ga = GROUP_ORDER.indexOf(a.item.group)
      const gb = GROUP_ORDER.indexOf(b.item.group)
      if (ga !== gb) return ga - gb
      return a.item.label.localeCompare(b.item.label)
    })
    return scored.slice(0, 40).map((s) => s.item)
  }, [items, query])

  // Keep the highlighted row in range when the list shrinks under typing.
  useEffect(() => {
    setActive((a) => (a >= matched.length ? 0 : a))
  }, [matched.length])

  useEffect(() => {
    if (!open) return undefined
    const onKey = (event) => {
      if (event.key === 'Escape') {
        event.preventDefault()
        onClose()
      } else if (event.key === 'ArrowDown') {
        event.preventDefault()
        setActive((a) => (matched.length ? (a + 1) % matched.length : 0))
      } else if (event.key === 'ArrowUp') {
        event.preventDefault()
        setActive((a) =>
          matched.length ? (a - 1 + matched.length) % matched.length : 0,
        )
      } else if (event.key === 'Enter') {
        event.preventDefault()
        const chosen = matched[active]
        if (chosen) {
          onClose()
          chosen.run()
        }
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, matched, active, onClose])

  useEffect(() => {
    const row = listRef.current?.querySelector('[data-active="true"]')
    row?.scrollIntoView({ block: 'nearest' })
  }, [active])

  if (!open) return null

  const groups = []
  for (const item of matched) {
    const last = groups[groups.length - 1]
    if (last && last.name === item.group) last.items.push(item)
    else groups.push({ name: item.group, items: [item] })
  }

  let index = -1

  return (
    <div
      className="overlay-in fixed inset-0 z-50 flex items-start justify-center bg-black/30 px-4 pt-[12vh] backdrop-blur-[2px]"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose()
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Command palette"
        className="palette-in flex max-h-[62vh] w-full max-w-xl flex-col overflow-hidden rounded-2xl border border-line-strong bg-surface-1 shadow-2xl"
      >
        <div className="flex items-center gap-3 border-b border-line px-4">
          <svg viewBox="0 0 16 16" aria-hidden="true" className="h-4 w-4 shrink-0 text-ink-3">
            <circle cx="7" cy="7" r="4.5" fill="none" stroke="currentColor" strokeWidth="1.5" />
            <path d="M10.5 10.5L14 14" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
          </svg>
          <input
            ref={inputRef}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Jump to a run, a compound, or a page"
            className="h-12 flex-1 bg-transparent text-sm text-ink-1 outline-none placeholder:text-ink-3"
          />
          <kbd className="shrink-0 rounded border border-line bg-surface-2 px-1.5 py-0.5 font-mono text-[10px] text-ink-3">
            esc
          </kbd>
        </div>

        <div ref={listRef} className="min-h-0 flex-1 overflow-auto py-1.5">
          {groups.length === 0 && (
            <p className="px-4 py-8 text-center text-xs text-ink-3">
              Nothing matches “{query}”.
            </p>
          )}
          {groups.map((group) => (
            <div key={group.name + index}>
              <p className="px-4 pb-1 pt-2 text-[10px] font-semibold uppercase tracking-wider text-ink-3">
                {group.name}
              </p>
              {group.items.map((item) => {
                index += 1
                const here = index
                const isActive = here === active
                return (
                  <button
                    key={item.id}
                    type="button"
                    data-active={isActive ? 'true' : 'false'}
                    onMouseEnter={() => setActive(here)}
                    onClick={() => {
                      onClose()
                      item.run()
                    }}
                    className={cx(
                      'settle flex w-full items-center gap-3 px-4 py-2 text-left',
                      isActive ? 'bg-accent-wash' : 'hover:bg-surface-2',
                    )}
                  >
                    {item.badge && (
                      <span
                        className={cx(
                          'w-12 shrink-0 text-right font-mono text-[11px] tnum',
                          isActive ? 'text-accent-strong' : 'text-ink-3',
                        )}
                      >
                        {item.badge}
                      </span>
                    )}
                    <span
                      className={cx(
                        'min-w-0 flex-1 truncate text-sm',
                        isActive ? 'text-accent-strong' : 'text-ink-1',
                      )}
                    >
                      {item.label}
                    </span>
                    {item.hint && (
                      <span className="shrink-0 text-[11px] text-ink-3">{item.hint}</span>
                    )}
                  </button>
                )
              })}
            </div>
          ))}
        </div>

        <div className="flex items-center gap-4 border-t border-line px-4 py-2 text-[10px] text-ink-3">
          <span>
            <kbd className="font-mono">↑↓</kbd> move
          </span>
          <span>
            <kbd className="font-mono">↵</kbd> open
          </span>
          <span className="ml-auto tnum">
            {matched.length} of {items.filter((i) => !i.disabled).length}
          </span>
        </div>
      </div>
    </div>
  )
}
