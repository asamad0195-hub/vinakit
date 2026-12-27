import React, { useRef, useState } from 'react'
import { api } from '../api'
import { Button, Field, Input, Note, Verdict, cx } from './ui'

// Choosing the receptor.
//
// Typing an ID into a box and pressing "start" asks someone to commit to a
// structure they have not seen. The entry is fetched here instead, and what
// it contains -- chains, bound ligands, waters, resolution -- is shown
// before anything is docked, because those are exactly the facts that
// decide where the box goes and whether the entry is the right one at all.

export default function StructurePicker({ value, onChange }) {
  const [pdbId, setPdbId] = useState('1M17')
  const [fetching, setFetching] = useState(false)
  const [error, setError] = useState('')
  const fileRef = useRef(null)

  async function fetchStructure() {
    const id = pdbId.trim()
    if (!id) return
    setFetching(true)
    setError('')
    try {
      const info = await api.fetchStructure(id)
      onChange({ kind: 'pdb', info, path: info.path, siteLigand: '' })
    } catch (exc) {
      setError(exc.message)
    } finally {
      setFetching(false)
    }
  }

  async function upload(event) {
    const file = event.target.files?.[0]
    if (!file) return
    setError('')
    try {
      const stored = await api.upload(file)
      onChange({ kind: 'file', path: stored.path, name: stored.name, siteLigand: '' })
    } catch (exc) {
      setError(exc.message)
    } finally {
      event.target.value = ''
    }
  }

  const info = value?.kind === 'pdb' ? value.info : null

  return (
    <div className="space-y-3">
      <Field
        label="Receptor"
        hint="Fetch an entry from the PDB and look at it first, or upload a structure of your own."
      >
        <div className="flex gap-2">
          <Input
            value={pdbId}
            placeholder="e.g. 1M17"
            onChange={(e) => setPdbId(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && fetchStructure()}
            className="font-mono uppercase"
            aria-label="PDB identifier"
          />
          <Button
            variant="primary"
            onClick={fetchStructure}
            disabled={fetching || !pdbId.trim()}
          >
            {fetching ? 'Fetching…' : 'Fetch'}
          </Button>
          <Button onClick={() => fileRef.current?.click()}>Upload</Button>
          <input
            ref={fileRef}
            type="file"
            accept=".pdb,.cif,.ent,.pdbqt"
            onChange={upload}
            className="hidden"
          />
        </div>
      </Field>

      {error && <Note tone="bad">{error}</Note>}

      {value?.kind === 'file' && (
        <Note tone="plain">
          Using uploaded file <span className="font-mono">{value.name}</span>.
        </Note>
      )}

      {info && <StructureSummary info={info} value={value} onChange={onChange} />}
    </div>
  )
}

function StructureSummary({ info, value, onChange }) {
  const ligands = info.hetero.filter((h) => !h.likely_buffer)
  const buffers = info.hetero.filter((h) => h.likely_buffer)

  return (
    <div className="space-y-3 rounded-xl border border-line bg-surface-2 p-3">
      <div>
        <div className="flex items-baseline gap-2">
          <span className="font-mono text-sm font-semibold text-ink-1">
            {info.pdb_id}
          </span>
          {info.resolution != null && (
            <span className="tnum text-xs text-ink-2">
              {info.resolution.toFixed(2)} Å
            </span>
          )}
          <span className="text-xs text-ink-2">{info.method}</span>
        </div>
        {info.title && (
          <p className="mt-1 text-xs leading-relaxed text-ink-2">
            {info.title.toLowerCase()}
          </p>
        )}
      </div>

      <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-ink-2">
        <span>
          <span className="tnum font-medium text-ink-1">{info.chains.length}</span>{' '}
          chain{info.chains.length === 1 ? '' : 's'}
          {' ('}
          {info.chains.map((c) => `${c.chain}:${c.n_residues}`).join(', ')}
          {')'}
        </span>
        <span>
          <span className="tnum font-medium text-ink-1">{info.n_waters}</span> waters
        </span>
        {info.n_models > 1 && (
          <span>
            <span className="tnum font-medium text-ink-1">{info.n_models}</span> models
          </span>
        )}
      </div>

      {info.n_models > 1 && (
        <Note tone="warn">
          This entry holds {info.n_models} models. The first is used unless you
          say otherwise; for an NMR ensemble that choice is a real one.
        </Note>
      )}

      <div>
        <p className="mb-1.5 text-xs font-semibold text-ink-1">
          Binding site
          <span className="ml-1.5 font-normal text-ink-2">
            {ligands.length > 0
              ? '— pick the bound ligand that marks it'
              : '— nothing bound; you will need residues or a blind box'}
          </span>
        </p>

        {ligands.length === 0 && (
          <Note tone="warn">
            No non-buffer ligand in this entry, so there is nothing to centre a
            box on. A run will need explicit site residues; it will not fall
            back to blind docking on its own.
          </Note>
        )}

        <div className="space-y-1">
          {ligands.map((het) => (
            <LigandChoice
              key={het.label + het.resname}
              het={het}
              selected={value.siteLigand === het.resname}
              onSelect={() => onChange({ ...value, siteLigand: het.resname })}
            />
          ))}
        </div>

        {buffers.length > 0 && (
          <details className="mt-2">
            <summary className="cursor-pointer text-2xs text-ink-2 hover:text-ink-1">
              {buffers.length} likely buffer or cryoprotectant component
              {buffers.length === 1 ? '' : 's'} hidden
            </summary>
            <div className="mt-1 space-y-1">
              {buffers.map((het) => (
                <LigandChoice
                  key={het.label + het.resname}
                  het={het}
                  selected={value.siteLigand === het.resname}
                  onSelect={() => onChange({ ...value, siteLigand: het.resname })}
                />
              ))}
            </div>
          </details>
        )}
      </div>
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
          : 'border-line bg-surface-1 hover:bg-surface-3',
      )}
    >
      <span className="font-mono text-xs font-semibold text-ink-1">{het.resname}</span>
      <span className="font-mono text-2xs text-ink-2">{het.label}</span>
      <span className="tnum text-2xs text-ink-2">{het.n_atoms} atoms</span>
      {het.likely_buffer && <Verdict value="warn">buffer</Verdict>}
      {selected && <span className="ml-auto text-2xs font-medium text-accent-strong">site</span>}
    </button>
  )
}
