import React, { useMemo, useState } from 'react'
import { Empty, Note, Verdict, cx } from './ui.jsx'

// Columns the pipeline writes, with the explanation each number needs.
// A header the reader cannot interpret is a header that gets misread, and
// sLE in particular is routinely quoted without the size caveat.
const COLUMN_META = {
  rank: { label: '#', align: 'right', width: 'w-10' },
  ligand: { label: 'Ligand', align: 'left' },
  compound: { label: 'Compound', align: 'left' },
  variant: { label: 'Variant', align: 'left' },
  affinity_kcal_mol: {
    label: 'Affinity',
    unit: 'kcal/mol',
    align: 'right',
    emphasis: true,
    help: 'Vina score for the best mode. More negative is better. Vina\u2019s own standard error is around 2.5 kcal/mol, so small gaps between compounds are not a ranking.',
  },
  sLE_kcal_per_heavy_atom: {
    label: 'sLE',
    align: 'right',
    help: 'Scaled ligand efficiency, \u2212\u0394G divided by heavy-atom count. Favours small molecules strongly: the weakest binder in a set can hold the best sLE purely by being small.',
  },
  SILE: {
    label: 'SILE',
    align: 'right',
    help: 'Size-independent ligand efficiency. Compresses the size bias that distorts sLE.',
  },
  lipophilicity_corrected: {
    label: 'LLE',
    align: 'right',
    help: 'Lipophilicity-corrected efficiency: affinity discounted by cLogP, so a score earned purely by being greasy is penalised.',
  },
  heavy_atoms: { label: 'HAC', align: 'right', help: 'Heavy-atom count.' },
  mw: { label: 'MW', unit: 'Da', align: 'right' },
  clogp: { label: 'cLogP', align: 'right' },
  tpsa: { label: 'TPSA', unit: '\u00c5\u00b2', align: 'right' },
  qed: { label: 'QED', align: 'right', help: 'Quantitative estimate of drug-likeness, 0 to 1.' },
  n_modes: { label: 'Modes', align: 'right' },
  percentile: { label: 'Pctile', align: 'right' },
  z_score: { label: 'z', align: 'right' },
}

// Shown by default, in this order, when the run wrote them. Everything else
// the pipeline records stays in results.csv rather than widening the table
// into something nobody reads.
const PREFERRED_COLUMNS = [
  'rank',
  'ligand',
  'affinity_kcal_mol',
  'sLE_kcal_per_heavy_atom',
  'SILE',
  'lipophilicity_corrected',
  'heavy_atoms',
  'qed',
  'n_modes',
]

function headerFor(key) {
  return COLUMN_META[key] || { label: key, align: 'right' }
}

export default function ResultsTable({ rows, columns, onSelect, selected, admetByName }) {
  const [sortKey, setSortKey] = useState('affinity_kcal_mol')
  const [ascending, setAscending] = useState(true)
  const [query, setQuery] = useState('')

  const visible = useMemo(
    () => PREFERRED_COLUMNS.filter((c) => columns.includes(c)),
    [columns],
  )

  const sorted = useMemo(() => {
    const filtered = query
      ? rows.filter((r) => String(r.ligand || '').toLowerCase().includes(query.toLowerCase()))
      : rows
    const copy = [...filtered]
    copy.sort((a, b) => {
      const x = a[sortKey]
      const y = b[sortKey]
      if (x === null || x === undefined) return 1
      if (y === null || y === undefined) return -1
      if (typeof x === 'number' && typeof y === 'number') return ascending ? x - y : y - x
      return ascending
        ? String(x).localeCompare(String(y))
        : String(y).localeCompare(String(x))
    })
    return copy
  }, [rows, sortKey, ascending, query])

  if (!rows.length) {
    return <Empty title="No ranked results yet" icon="▤" />
  }

  // How many compounds sit within 1 kcal/mol of the best? Vina cannot
  // separate those, and saying so beside the table is the difference
  // between a shortlist and a false ranking.
  const best = Math.min(...rows.map((r) => r.affinity_kcal_mol ?? Infinity))
  const tied = rows.filter((r) => (r.affinity_kcal_mol ?? Infinity) - best <= 1.0).length

  return (
    <div className="flex h-full min-h-0 flex-col gap-3">
      <div className="flex items-center gap-3">
        <input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Filter by name"
          className="w-56 rounded-lg border border-ink-600 bg-ink-900/80 px-3 py-1.5 text-xs text-slate-100 placeholder:text-slate-600 focus:border-accent/60 focus:outline-none"
        />
        <span className="text-2xs text-slate-500">
          {sorted.length} of {rows.length} compounds
        </span>
      </div>

      {tied > 1 && (
        <Note tone="warn">
          {tied} compounds score within 1 kcal/mol of the best. Vina cannot distinguish
          these from one another, so treat the top of this table as an unordered
          shortlist and do not read small differences as a ranking.
        </Note>
      )}

      <div className="min-h-0 flex-1 overflow-auto rounded-xl border border-ink-600/70">
        <table className="w-full border-collapse text-xs">
          <thead className="sticky top-0 z-10 bg-ink-800">
            <tr>
              {visible.map((key) => {
                const meta = headerFor(key)
                return (
                  <th
                    key={key}
                    title={meta.help}
                    onClick={() => {
                      if (sortKey === key) setAscending((v) => !v)
                      else {
                        setSortKey(key)
                        setAscending(key === 'affinity_kcal_mol' || key === 'rank')
                      }
                    }}
                    className={cx(
                      'cursor-pointer select-none whitespace-nowrap border-b border-ink-600 px-3 py-2',
                      'font-semibold text-slate-300 hover:text-accent-soft',
                      meta.align === 'right' ? 'text-right' : 'text-left',
                      meta.width,
                    )}
                  >
                    <span className="inline-flex items-center gap-1">
                      {meta.label}
                      {meta.help && <span className="text-slate-600">ⓘ</span>}
                      {sortKey === key && (
                        <span className="text-accent">{ascending ? '▲' : '▼'}</span>
                      )}
                    </span>
                    {meta.unit && (
                      <span className="block text-2xs font-normal text-slate-500">
                        {meta.unit}
                      </span>
                    )}
                  </th>
                )
              })}
              {admetByName && (
                <th className="border-b border-ink-600 px-3 py-2 text-left font-semibold text-slate-300">
                  Flags
                </th>
              )}
            </tr>
          </thead>
          <tbody>
            {sorted.map((row, index) => {
              const name = row.ligand
              const isSelected = selected === name
              const profile = admetByName?.[row.compound] || admetByName?.[name]
              return (
                <tr
                  key={`${name}-${index}`}
                  onClick={() => onSelect?.(name)}
                  className={cx(
                    'cursor-pointer border-b border-ink-700/50 transition-colors',
                    isSelected ? 'bg-accent/10' : 'hover:bg-ink-700/40',
                  )}
                >
                  {visible.map((key) => {
                    const meta = headerFor(key)
                    const value = row[key]
                    return (
                      <td
                        key={key}
                        className={cx(
                          'whitespace-nowrap px-3 py-2',
                          meta.align === 'right' ? 'tnum text-right' : 'text-left',
                          key === 'ligand'
                            ? 'font-medium text-slate-100'
                            : 'text-slate-300',
                          meta.emphasis && 'font-mono font-semibold text-accent-soft',
                        )}
                      >
                        {formatCell(value)}
                      </td>
                    )
                  })}
                  {admetByName && (
                    <td className="px-3 py-2">
                      <AdmetFlags profile={profile} />
                    </td>
                  )}
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function formatCell(value) {
  if (value === null || value === undefined || value === '') return <span className="text-slate-600">—</span>
  if (typeof value === 'number') {
    return Number.isInteger(value) ? value : value.toFixed(3).replace(/0+$/, '').replace(/\.$/, '')
  }
  if (typeof value === 'boolean') return value ? 'yes' : 'no'
  return String(value)
}

function AdmetFlags({ profile }) {
  if (!profile || !profile.ok) return <span className="text-slate-600">—</span>
  const flags = []
  const lip = profile.rules?.lipinski
  if (lip && !lip.passed) flags.push(['warn', `Ro5 ×${lip.n_violations}`])
  if (profile.alerts?.length) flags.push(['warn', `${profile.alerts.length} alert`])
  const sa = profile.rules?.sa_score
  if (sa && !sa.passed) flags.push(['warn', 'hard synth'])
  if (!flags.length) return <Verdict value="pass">clean</Verdict>
  return (
    <span className="flex flex-wrap gap-1">
      {flags.map(([tone, label]) => (
        <Verdict key={label} value={tone}>
          {label}
        </Verdict>
      ))}
    </span>
  )
}
