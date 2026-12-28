import React, { useMemo, useState } from 'react'
import { cx, Chevron } from './ui.jsx'

/**
 * The compound switcher.
 *
 * Switching compounds used to mean finding the right row in a table that
 * sits below the viewer, which is both a scroll and a hunt, and gave no
 * sign that anything had changed except the panels quietly redrawing.
 * This keeps every compound in view beside the thing it is being compared
 * in, so switching is one click and the change is visible.
 *
 * The bar behind each name is the affinity, drawn against the best and
 * worst in this run. It is a relative reading inside one screen and
 * nothing more: Vina scores are not comparable between targets, and a long
 * bar does not mean a good compound. The axis note says so rather than
 * leaving the bar to imply otherwise.
 *
 * Protomers are folded under their parent compound. A screen of 40
 * molecules that each enumerate two or three protonation states produces
 * 100-odd rows, where the user thinks in molecules. The parent shows the
 * best-scoring state and says how many are hidden.
 *
 * Grouping uses the `compound` and `variant` fields the API already
 * returns, not the display label. Splitting "gefitinib [protomer 1/2]" on
 * a bracket would work until something else in a name contained one.
 */

export default function CompoundRail({
  rows,
  selected,
  onSelect,
  collapsed,
  onToggleCollapse,
}) {
  const [filter, setFilter] = useState('')
  const [expanded, setExpanded] = useState(() => new Set())

  const { groups, best, worst } = useMemo(() => {
    const scores = rows
      .map((r) => Number(r.affinity_kcal_mol))
      .filter((n) => Number.isFinite(n))
    const lo = scores.length ? Math.min(...scores) : 0
    const hi = scores.length ? Math.max(...scores) : 0

    const byParent = new Map()
    for (const row of rows) {
      const key = row.compound || row.ligand || ''
      if (!byParent.has(key)) byParent.set(key, [])
      byParent.get(key).push(row)
    }

    const made = []
    for (const [name, members] of byParent) {
      const sorted = [...members].sort(
        (a, b) => Number(a.affinity_kcal_mol) - Number(b.affinity_kcal_mol),
      )
      made.push({ name, members: sorted, lead: sorted[0] })
    }
    made.sort(
      (a, b) =>
        Number(a.lead?.affinity_kcal_mol) - Number(b.lead?.affinity_kcal_mol),
    )
    return { groups: made, best: lo, worst: hi }
  }, [rows])

  const shown = useMemo(() => {
    const needle = filter.trim().toLowerCase()
    if (!needle) return groups
    return groups.filter((g) => g.name.toLowerCase().includes(needle))
  }, [groups, filter])

  // Width of the affinity bar, 0 at the weakest score in the run and full
  // at the strongest. A single-compound run has no spread, so it gets a
  // full bar rather than a divide-by-zero.
  const widthFor = (affinity) => {
    const value = Number(affinity)
    if (!Number.isFinite(value)) return 0
    if (worst === best) return 100
    return Math.max(4, ((worst - value) / (worst - best)) * 100)
  }

  if (collapsed) {
    return (
      <button
        type="button"
        onClick={onToggleCollapse}
        title="Show compounds"
        className="settle flex h-full w-10 shrink-0 flex-col items-center gap-2 rounded-xl border border-line bg-surface-1 py-3 hover:bg-surface-2"
      >
        <Chevron open={false} />
        <span
          className="text-[10px] font-semibold uppercase tracking-wider text-ink-3"
          style={{ writingMode: 'vertical-rl' }}
        >
          {groups.length} compounds
        </span>
      </button>
    )
  }

  return (
    <div className="flex h-full min-h-0 w-56 shrink-0 flex-col rounded-xl border border-line bg-surface-1">
      <div className="flex items-center gap-1.5 border-b border-line px-2 py-2">
        <input
          value={filter}
          onChange={(event) => setFilter(event.target.value)}
          placeholder="Filter"
          aria-label="Filter compounds"
          className="h-7 min-w-0 flex-1 rounded-md border border-line bg-surface-2 px-2 text-xs text-ink-1 outline-none placeholder:text-ink-3 focus:border-accent"
        />
        <button
          type="button"
          onClick={onToggleCollapse}
          title="Hide compounds"
          className="settle rounded-md p-1 text-ink-3 hover:bg-surface-2 hover:text-ink-1"
        >
          <Chevron open className="rotate-180" />
        </button>
      </div>

      <div className="min-h-0 flex-1 overflow-auto p-1.5">
        {shown.length === 0 && (
          <p className="px-2 py-6 text-center text-[11px] text-ink-3">
            Nothing matches.
          </p>
        )}

        {shown.map((group) => {
          const many = group.members.length > 1
          const isOpen = expanded.has(group.name)
          const activeHere = group.members.some((m) => m.ligand === selected)
          return (
            <div key={group.name} className="mb-0.5">
              <button
                type="button"
                onClick={() => onSelect(group.lead.ligand)}
                data-compound={group.name}
                className={cx(
                  'settle group relative block w-full overflow-hidden rounded-lg px-2 py-1.5 text-left',
                  activeHere ? 'bg-accent-wash' : 'hover:bg-surface-2',
                )}
              >
                <span
                  aria-hidden="true"
                  className={cx(
                    'score-bar absolute inset-y-0 left-0 rounded-lg',
                    activeHere ? 'bg-accent/15' : 'bg-surface-3/70',
                  )}
                  style={{ width: `${widthFor(group.lead.affinity_kcal_mol)}%` }}
                />
                <span className="relative flex items-baseline gap-2">
                  <span
                    className={cx(
                      'min-w-0 flex-1 truncate text-xs',
                      activeHere ? 'font-semibold text-accent-strong' : 'text-ink-1',
                    )}
                  >
                    {group.name}
                  </span>
                  <span
                    className={cx(
                      'shrink-0 font-mono text-[11px] tnum',
                      activeHere ? 'text-accent-strong' : 'text-ink-2',
                    )}
                  >
                    {Number(group.lead.affinity_kcal_mol).toFixed(1)}
                  </span>
                </span>
              </button>

              {many && (
                <>
                  <button
                    type="button"
                    onClick={() =>
                      setExpanded((previous) => {
                        const next = new Set(previous)
                        if (next.has(group.name)) next.delete(group.name)
                        else next.add(group.name)
                        return next
                      })
                    }
                    className="settle ml-2 flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] text-ink-3 hover:bg-surface-2 hover:text-ink-2"
                  >
                    <Chevron open={isOpen} className="h-3 w-3" />
                    {group.members.length} protonation states
                  </button>
                  <div
                    data-open={isOpen ? 'true' : 'false'}
                    className="disclosure"
                  >
                    <div className="disclosure-inner">
                      <div className="ml-3 border-l border-line pl-1.5 pt-0.5">
                        {group.members.map((member) => (
                          <button
                            key={member.ligand}
                            type="button"
                            onClick={() => onSelect(member.ligand)}
                            className={cx(
                              'settle flex w-full items-baseline gap-2 rounded px-1.5 py-1 text-left',
                              member.ligand === selected
                                ? 'bg-accent-wash text-accent-strong'
                                : 'hover:bg-surface-2',
                            )}
                          >
                            <span className="min-w-0 flex-1 truncate text-[11px] text-ink-2">
                              {member.variant || member.ligand}
                            </span>
                            <span className="shrink-0 font-mono text-[10px] text-ink-3 tnum">
                              {Number(member.affinity_kcal_mol).toFixed(1)}
                            </span>
                          </button>
                        ))}
                      </div>
                    </div>
                  </div>
                </>
              )}
            </div>
          )
        })}
      </div>

      <p className="border-t border-line px-2.5 py-1.5 text-[10px] leading-snug text-ink-3">
        Bars span this run only. Vina scores do not compare across targets.
      </p>
    </div>
  )
}
