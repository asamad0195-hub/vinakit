import React from 'react'
import { Button, Empty, Note, Verdict, cx } from './ui.jsx'

/**
 * Every binding mode for one ligand, and how each compares to the crystal
 * pose.
 *
 * The two RMSD questions are kept apart in the layout, not merged into one
 * tick, because they answer different things: best-of-modes asks whether
 * the search can reach the experimental pose, mode 1 asks whether the
 * scoring function ranks it first. A screen depends entirely on the second.
 */
export default function PosePanel({
  ligand,
  comparison,
  selectedModes,
  onToggleMode,
  onSetModes,
}) {
  if (!ligand) {
    return <Empty title="Select a compound" icon="◎">
      Pick a row in the results table to see its binding modes.
    </Empty>
  }

  const modes = ligand.modes || []

  return (
    <div className="space-y-4">
      {ligand.score_degenerate && (
        <Note tone="warn">
          {ligand.notes?.[0] ||
            'Several modes are energetically tied but spatially distinct, so mode 1 is one candidate among several rather than the predicted binding mode.'}
        </Note>
      )}

      {comparison && comparison.mode1_rmsd !== null && (
        <CrystalComparison comparison={comparison} />
      )}

      <div>
        <div className="mb-2 flex items-center justify-between gap-2">
          <h3 className="text-2xs font-semibold uppercase tracking-wider text-ink-2">
            Binding modes
            <span className="ml-2 font-normal normal-case tracking-normal text-ink-2">
              click to show or hide
            </span>
          </h3>
          {onSetModes && (
            <div className="flex shrink-0 gap-1">
              <Button
                size="sm"
                variant="ghost"
                onClick={() => onSetModes(modes.map((m) => m.mode))}
              >
                All {modes.length}
              </Button>
              <Button size="sm" variant="ghost" onClick={() => onSetModes([1])}>
                Best only
              </Button>
            </div>
          )}
        </div>
        <div className="overflow-hidden rounded-xl border border-line">
          <table className="w-full border-collapse text-xs">
            <thead className="bg-surface-1">
              <tr className="text-ink-1">
                <th className="px-3 py-2 text-left font-semibold">Mode</th>
                <th className="px-3 py-2 text-right font-semibold">
                  Affinity
                  <span className="block text-2xs font-normal text-ink-2">kcal/mol</span>
                </th>
                <th
                  className="px-3 py-2 text-right font-semibold"
                  title="RMSD from mode 1, as Vina reports it"
                >
                  From mode 1
                  <span className="block text-2xs font-normal text-ink-2">Å</span>
                </th>
                <th
                  className="px-3 py-2 text-right font-semibold"
                  title="Symmetry-corrected RMSD from the crystal pose, without superposition"
                >
                  From crystal
                  <span className="block text-2xs font-normal text-ink-2">Å</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {modes.map((mode) => {
                const shown = selectedModes?.includes(mode.mode)
                return (
                  <tr
                    key={mode.mode}
                    onClick={() => onToggleMode?.(mode.mode)}
                    className={cx(
                      'cursor-pointer border-t border-line transition-colors',
                      shown ? 'bg-accent/10' : 'hover:bg-surface-2',
                    )}
                  >
                    <td className="px-3 py-2">
                      <span className="inline-flex items-center gap-2">
                        <span
                          className={cx(
                            'h-2 w-2 rounded-full border',
                            shown ? 'border-accent bg-accent' : 'border-line',
                          )}
                        />
                        <span className="font-mono text-ink-1">{mode.mode}</span>
                      </span>
                    </td>
                    <td className="tnum px-3 py-2 text-right font-mono font-semibold text-accent-strong">
                      {mode.affinity?.toFixed(2)}
                    </td>
                    <td className="tnum px-3 py-2 text-right text-ink-2">
                      {mode.rmsd_from_mode1_lb?.toFixed(2) ?? '—'}
                    </td>
                    <td className="tnum px-3 py-2 text-right">
                      {mode.rmsd_from_crystal === null || mode.rmsd_from_crystal === undefined ? (
                        <span className="text-ink-3">—</span>
                      ) : (
                        <span
                          className={cx(
                            'font-mono',
                            mode.recovers_crystal_pose ? 'text-good' : 'text-ink-1',
                          )}
                        >
                          {mode.rmsd_from_crystal.toFixed(2)}
                        </span>
                      )}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}

function CrystalComparison({ comparison }) {
  const {
    mode1_rmsd: mode1,
    best_rmsd: best,
    best_mode: bestMode,
    scoring_recovers: scoring,
    sampling_recovers: sampling,
    verdict,
    caveats = [],
    heavy_atoms: heavyAtoms,
  } = comparison

  return (
    <div className="rounded-xl border border-line bg-surface-1 p-4">
      <h3 className="mb-3 text-2xs font-semibold uppercase tracking-wider text-ink-2">
        Compared with the crystal ligand
      </h3>
      <div className="grid gap-3 sm:grid-cols-2">
        <Metric
          label="Scoring"
          sublabel="is mode 1 the native pose?"
          value={mode1}
          ok={scoring}
          detail={`mode 1, ${heavyAtoms} heavy atoms`}
        />
        <Metric
          label="Sampling"
          sublabel="can the search reach it at all?"
          value={best}
          ok={sampling}
          detail={bestMode ? `best was mode ${bestMode}` : ''}
        />
      </div>
      <p className="mt-3 text-2xs leading-relaxed text-ink-2">{verdict}</p>
      {caveats.map((caveat) => (
        <Note key={caveat} tone="warn" className="mt-2">
          {caveat}
        </Note>
      ))}
    </div>
  )
}

function Metric({ label, sublabel, value, ok, detail }) {
  return (
    <div className="rounded-lg border border-line bg-surface-2 px-3 py-2.5">
      <div className="flex items-center justify-between gap-2">
        <span className="text-2xs font-semibold uppercase tracking-wider text-ink-2">
          {label}
        </span>
        <Verdict value={ok ? 'pass' : 'fail'}>{ok ? 'recovered' : 'not recovered'}</Verdict>
      </div>
      <div className="mt-1.5 flex items-baseline gap-1.5">
        <span className="tnum font-mono text-2xl font-semibold text-ink-1">
          {value === null || value === undefined ? '—' : value.toFixed(2)}
        </span>
        <span className="text-xs text-ink-2">Å RMSD</span>
      </div>
      <p className="mt-0.5 text-2xs text-ink-2">{sublabel}</p>
      {detail && <p className="text-2xs text-ink-3">{detail}</p>}
    </div>
  )
}
