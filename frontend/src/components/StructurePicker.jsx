import React, { useRef, useState } from 'react'
import { api } from '../api'
import { Button, Field, Input, Note, Spinner } from './ui'
import SiteChooser from './SiteChooser'

// Choosing the receptor.
//
// Typing an ID into a box and pressing "start" asks someone to commit to a
// structure they have not seen. The entry is read here instead -- fetched
// from the PDB or uploaded, both are inspected the same way -- and what it
// contains is shown before anything is docked: chains, bound ligands,
// waters, resolution. Those are exactly the facts that decide where the
// box goes and whether the entry is the right one at all.

export default function StructurePicker({ value, onChange }) {
  const [pdbId, setPdbId] = useState('1M17')
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const fileRef = useRef(null)

  async function fetchStructure() {
    const id = pdbId.trim()
    if (!id) return
    setBusy('Fetching from the PDB…')
    setError('')
    try {
      const info = await api.fetchStructure(id)
      onChange({ kind: 'pdb', info, path: info.path, site: defaultSite(info) })
    } catch (exc) {
      setError(exc.message)
    } finally {
      setBusy('')
    }
  }

  async function upload(event) {
    const file = event.target.files?.[0]
    if (!file) return
    setBusy('Reading the file…')
    setError('')
    try {
      const stored = await api.upload(file)
      // Describe it too, so an uploaded structure with nothing bound says
      // so now rather than at the end of a failed run.
      let info = null
      try {
        info = await api.describeStructure(stored.path)
      } catch {
        /* a format the parser does not read; the run can still try */
      }
      onChange({
        kind: 'file',
        path: stored.path,
        name: stored.name,
        info,
        site: defaultSite(info),
      })
    } catch (exc) {
      setError(exc.message)
    } finally {
      setBusy('')
      event.target.value = ''
    }
  }

  const info = value?.info || null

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
            disabled={Boolean(busy) || !pdbId.trim()}
          >
            Fetch
          </Button>
          <Button onClick={() => fileRef.current?.click()} disabled={Boolean(busy)}>
            Upload
          </Button>
          <input
            ref={fileRef}
            type="file"
            accept=".pdb,.cif,.ent,.pdbqt"
            onChange={upload}
            className="hidden"
          />
        </div>
      </Field>

      {busy && <Spinner label={busy} />}
      {error && <Note tone="bad">{error}</Note>}

      {value?.kind === 'file' && (
        <Note tone="plain">
          Using uploaded file <span className="font-mono">{value.name}</span>
          {!info && ' — this format was not parsed here, so its contents are not listed.'}
        </Note>
      )}

      {info && <Summary info={info} />}

      {value?.path && (
        <div className="rounded-xl border border-line bg-surface-2 p-3">
          <SiteChooser
            site={value.site}
            hetero={info?.hetero}
            onChange={(site) => onChange({ ...value, site })}
          />
        </div>
      )}
    </div>
  )
}

// Start on the mode the structure can actually support.
function defaultSite(info) {
  const ligands = (info?.hetero || []).filter((h) => !h.likely_buffer)
  if (ligands.length) return { mode: 'ligand', ligand: ligands[0].resname }
  return { mode: 'residues', residues: '' }
}

function Summary({ info }) {
  return (
    <div className="rounded-xl border border-line bg-surface-2 p-3">
      <div className="flex items-baseline gap-2">
        <span className="font-mono text-sm font-semibold text-ink-1">
          {info.pdb_id}
        </span>
        {info.resolution != null && (
          <span className="tnum text-xs text-ink-2">
            {info.resolution.toFixed(2)} Å
          </span>
        )}
        {info.method && <span className="text-xs text-ink-2">{info.method}</span>}
      </div>

      {info.title && (
        <p className="mt-1 text-xs leading-relaxed text-ink-2">
          {info.title.toLowerCase()}
        </p>
      )}

      <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-ink-2">
        <span>
          <span className="tnum font-medium text-ink-1">{info.chains.length}</span>{' '}
          chain{info.chains.length === 1 ? '' : 's'}
          {info.chains.length > 0 && (
            <> ({info.chains.map((c) => `${c.chain}:${c.n_residues}`).join(', ')})</>
          )}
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
        <Note tone="warn" className="mt-2">
          This entry holds {info.n_models} models. The first is used unless you
          say otherwise; for an NMR ensemble that choice is a real one.
        </Note>
      )}
    </div>
  )
}
