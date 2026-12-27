import React from 'react'
import { Field, Input, Note, Verdict, cx } from './ui'

/*
 * Where the box goes.
 *
 * The pipeline refuses to guess this: with no bound ligand, no SITE record
 * and nothing given, a non-interactive run stops rather than quietly
 * docking against the whole protein. That refusal is correct, but the app
 * previously offered only "binding site ligand", so a receptor with
 * nothing bound -- a model, an apo structure, a stripped file -- could not
 * be run from the window at all. It failed with a message naming four
 * remedies, none of which the interface provided.
 *
 * All four are here.
 */

const MODES = [
  ['ligand', 'Bound ligand', 'Centre on a ligand already in the structure'],
  ['residues', 'Residues', 'Centre on residues you name'],
  ['box', 'Box', 'Give the centre and size directly'],
  ['blind', 'Whole protein', 'Search everywhere — rarely what you want'],
]

export default function SiteChooser({ site, onChange, hetero }) {
  const ligands = (hetero || []).filter((h) => !h.likely_buffer)
  const buffers = (hetero || []).filter((h) => h.likely_buffer)
  const mode = site?.mode || (ligands.length ? 'ligand' : 'residues')

  function set(patch) {
    onChange({ ...site, mode, ...patch })
  }

  return (
    <div className="space-y-2.5">
      <div>
        <span className="mb-1.5 block text-xs font-semibold text-ink-1">
          Binding site
        </span>
        <div className="grid grid-cols-2 gap-1 sm:grid-cols-4">
          {MODES.map(([key, label, hint]) => (
            <button
              key={key}
              type="button"
              title={hint}
              onClick={() => onChange({ ...site, mode: key })}
              className={cx(
                'rounded-lg border px-2 py-1.5 text-2xs font-medium transition',
                mode === key
                  ? 'border-accent bg-accent-wash text-accent-strong'
                  : 'border-line bg-surface-1 text-ink-2 hover:bg-surface-2',
              )}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {mode === 'ligand' && (
        <div className="space-y-1">
          {ligands.length === 0 && (
            <Note tone="warn">
              Nothing suitable is bound in this structure, so there is no
              ligand to centre on. Name the site residues instead, or give a
              box.
            </Note>
          )}
          {ligands.map((het) => (
            <LigandChoice
              key={het.label + het.resname}
              het={het}
              selected={site?.ligand === het.resname}
              onSelect={() => set({ ligand: het.resname })}
            />
          ))}
          {buffers.length > 0 && (
            <details>
              <summary className="cursor-pointer text-2xs text-ink-2 hover:text-ink-1">
                {buffers.length} likely buffer or cryoprotectant component
                {buffers.length === 1 ? '' : 's'}
              </summary>
              <div className="mt-1 space-y-1">
                {buffers.map((het) => (
                  <LigandChoice
                    key={het.label + het.resname}
                    het={het}
                    selected={site?.ligand === het.resname}
                    onSelect={() => set({ ligand: het.resname })}
                  />
                ))}
              </div>
            </details>
          )}
          {ligands.length === 0 && buffers.length === 0 && hetero && (
            <p className="text-2xs text-ink-2">
              No heteroatom residues at all were found.
            </p>
          )}
        </div>
      )}

      {mode === 'residues' && (
        <Field hint="Chain and number, comma separated — for example A:790, A:797. The box is centred on them with the usual padding.">
          <Input
            value={site?.residues || ''}
            placeholder="A:790, A:797"
            onChange={(e) => set({ residues: e.target.value })}
            className="font-mono"
          />
        </Field>
      )}

      {mode === 'box' && (
        <div className="space-y-2">
          <Field hint="Centre, in Ångström, in the structure's own frame.">
            <div className="grid grid-cols-3 gap-2">
              {['x', 'y', 'z'].map((axis, index) => (
                <Input
                  key={axis}
                  type="number"
                  step="0.1"
                  placeholder={`centre ${axis}`}
                  value={site?.center?.[index] ?? ''}
                  onChange={(e) => {
                    const next = [...(site?.center || ['', '', ''])]
                    next[index] = e.target.value
                    set({ center: next })
                  }}
                  className="tnum"
                />
              ))}
            </div>
          </Field>
          <Field hint="Size, in Ångström. A box much larger than the pocket dilutes the search; one too small truncates poses.">
            <div className="grid grid-cols-3 gap-2">
              {['x', 'y', 'z'].map((axis, index) => (
                <Input
                  key={axis}
                  type="number"
                  step="0.5"
                  placeholder={`size ${axis}`}
                  value={site?.size?.[index] ?? ''}
                  onChange={(e) => {
                    const next = [...(site?.size || ['', '', ''])]
                    next[index] = e.target.value
                    set({ size: next })
                  }}
                  className="tnum"
                />
              ))}
            </div>
          </Field>
        </div>
      )}

      {mode === 'blind' && (
        <Note tone="warn">
          Whole-protein docking searches a box around everything. The search
          space is far larger than Vina's sampling was tuned for, so poses
          are less reliable and scores are not comparable with a focused run.
          Use it to find candidate pockets, not to rank compounds.
        </Note>
      )}
    </div>
  )
}

function LigandChoice({ het, selected, onSelect }) {
  return (
    <button
      type="button"
      onClick={onSelect}
      className={cx(
        'flex w-full items-center gap-2 rounded-lg border px-2.5 py-1.5 text-left transition',
        selected
          ? 'border-accent bg-accent-wash'
          : 'border-line bg-surface-1 hover:bg-surface-2',
      )}
    >
      <span className="font-mono text-xs font-semibold text-ink-1">
        {het.resname}
      </span>
      <span className="font-mono text-2xs text-ink-2">{het.label}</span>
      <span className="tnum text-2xs text-ink-2">{het.n_atoms} atoms</span>
      {het.likely_buffer && <Verdict value="warn">buffer</Verdict>}
      {selected && (
        <span className="ml-auto text-2xs font-medium text-accent-strong">site</span>
      )}
    </button>
  )
}
