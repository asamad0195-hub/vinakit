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

export default function StructurePicker({ value, onChange, preview, pending }) {
  const [pdbId, setPdbId] = useState('1M17')
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const fileRef = useRef(null)

  async function fetchStructure() {
    const id = pdbId.trim()
    if (!id) return
    // A PDB ID starts with a digit; a UniProt accession never does. Say
    // which database is being asked, so a slow AlphaFold fetch does not
    // look like a slow PDB one.
    setBusy(
      /^[0-9]/.test(id) ? 'Fetching from the PDB…' : 'Fetching from AlphaFold…',
    )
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
        hint="A PDB ID fetches the experimental structure; a UniProt accession fetches the AlphaFold prediction. Or upload your own."
      >
        <div className="flex gap-2">
          <Input
            value={pdbId}
            placeholder="e.g. 1M17 or P00533"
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
            preview={preview}
            pending={pending}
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

// AlphaFold models arrive with no ligand, so the site question is open and
// a chunk of the chain is usually disordered. Both facts change what the
// user should do next, so they belong here, beside the choice.
function PredictedNotice({ predicted }) {
  const bands = [
    ['very high', predicted.fraction_very_high, 'bg-emerald-500'],
    ['confident', predicted.fraction_confident, 'bg-sky-500'],
    ['low', predicted.fraction_low, 'bg-amber-500'],
    ['very low', predicted.fraction_very_low, 'bg-rose-500'],
  ]
  return (
    <div className="mt-2 rounded-xl border border-amber-300 bg-amber-50 p-3">
      <div className="flex items-baseline gap-2">
        <span className="text-xs font-semibold uppercase tracking-wide text-amber-900">
          Predicted model
        </span>
        <span className="tnum text-xs text-amber-900">
          AlphaFold v{predicted.version} · mean pLDDT {predicted.mean_plddt}
        </span>
      </div>

      <div className="mt-2 flex h-2 overflow-hidden rounded-full">
        {bands.map(([name, fraction, colour]) =>
          fraction > 0 ? (
            <div
              key={name}
              className={colour}
              style={{ width: `${fraction * 100}%` }}
              title={`${name}: ${Math.round(fraction * 100)}%`}
            />
          ) : null,
        )}
      </div>
      <div className="mt-1 flex flex-wrap gap-x-3 text-[11px] text-amber-900">
        {bands.map(([name, fraction]) =>
          fraction > 0 ? (
            <span key={name}>
              {Math.round(fraction * 100)}% {name}
            </span>
          ) : null,
        )}
      </div>

      {(predicted.notes || []).map((note) => (
        <p key={note} className="mt-2 text-xs leading-relaxed text-amber-900">
          {note}
        </p>
      ))}
    </div>
  )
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

      {info.predicted && <PredictedNotice predicted={info.predicted} />}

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
