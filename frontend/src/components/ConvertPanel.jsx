import React, { useEffect, useMemo, useState } from 'react'
import { api } from '../api'
import { reveal, saveText } from '../save.js'
import { Button, Checkbox, Empty, Field, Note, Panel, Select, Spinner, Verdict } from './ui'

// The scores and the contacts are written to separate files by the
// pipeline, because one is per ligand and the other per residue. The table
// people want for a paper has both, so it is offered here as its own
// download rather than left as a join to do by hand in a spreadsheet.
export function ContactsExport({ runId }) {
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')

  const [saved, setSaved] = useState('')
  const [savedPath, setSavedPath] = useState('')

  async function download(layout) {
    setBusy(layout)
    setError('')
    setSaved('')
    try {
      const response = await fetch(
        `/api/runs/${encodeURIComponent(runId)}/contacts?layout=${layout}`,
      )
      if (!response.ok) {
        const body = await response.json().catch(() => ({}))
        throw new Error(body.detail || `export failed (${response.status})`)
      }
      const name = `${runId}_${layout === 'wide' ? 'contacts_by_ligand' : 'contacts'}.csv`
      const result = await saveText(await response.text(), name, 'text/csv')
      if (result.cancelled) {
        setSaved('')
        setSavedPath('')
      } else {
        setSaved(result.path ? `Saved to ${result.path}` : `Saved ${name}`)
        setSavedPath(result.revealable ? result.path || '' : '')
      }
    } catch (exc) {
      setError(exc.message)
    } finally {
      setBusy('')
    }
  }

  return (
    <Panel
      collapsible
      title="Scores with contacts"
      subtitle="Affinity joined to the residues each pose touches"
    >
      <div className="flex flex-wrap gap-2">
        <Button onClick={() => download('long')} disabled={Boolean(busy)}>
          {busy === 'long' ? 'Preparing…' : 'Save CSV · one row per residue'}
        </Button>
        <Button
          variant="ghost"
          onClick={() => download('wide')}
          disabled={Boolean(busy)}
        >
          {busy === 'wide' ? 'Preparing…' : 'Save CSV · one row per ligand'}
        </Button>
      </div>
      <p className="mt-2 text-2xs leading-relaxed text-ink-2">
        One row per residue is the shape to filter and plot. One row per
        ligand collapses the residues into grouped columns — hydrogen
        bonds, hydrophobic, π-stacking, salt bridges — which is the shape
        for a manuscript table.
      </p>
      <Note className="mt-2">
        Contacts come from the top-scoring pose, not from every mode, and
        from a <em>docked</em> pose rather than an experimental complex.
        They describe what the scoring function favoured. The caveat is
        repeated in the file's header so it survives a copy-paste.
      </Note>
      {saved && (
        <Note tone="good" className="mt-2">
          <span className="break-all">{saved}</span>
          {savedPath && (
            <button
              type="button"
              onClick={() => reveal(savedPath)}
              className="ml-2 whitespace-nowrap underline underline-offset-2"
            >
              Show in Finder
            </button>
          )}
        </Note>
      )}
      {error && (
        <p className="mt-2 text-2xs text-rose-600">{error}</p>
      )}
    </Panel>
  )
}

// SYBYL mol2 export.
//
// The thing worth surfacing here is *how* the bonds in the output were
// arrived at. A pose written straight from PDBQT has its bonds guessed from
// interatomic distance and is missing every non-polar hydrogen, because
// PDBQT states no bonds and merges those hydrogens away. The same pose
// rebuilt from the SMILES Meeko recorded has both. Both files open happily
// in any viewer, and only one of them is right, so the route taken is
// reported for every file rather than left for the user to discover
// downstream.

const GROUPS = [
  ['poses', 'Poses', 'Individual docked poses. SDF states its bonds; PDBQT does not.'],
  ['docked', 'Docked output', 'All modes per ligand, as Vina wrote them.'],
  ['ligands', 'Prepared ligands', 'Inputs as they went into docking.'],
  ['receptor', 'Receptor', 'The prepared protein.'],
]

const CHARGE_CHOICES = [
  ['gasteiger', 'Gasteiger - the usual choice for mol2'],
  ['mmff94', 'MMFF94'],
  ['eem', 'EEM'],
  ['none', 'None - leave the charge column at zero'],
]

export default function ConvertPanel({ runId }) {
  const [files, setFiles] = useState(null)
  const [chosen, setChosen] = useState(() => new Set())
  const [charges, setCharges] = useState('gasteiger')
  const [poseLimit, setPoseLimit] = useState('all')
  const [busy, setBusy] = useState(false)
  const [results, setResults] = useState(null)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!runId) {
      setFiles(null)
      return
    }
    let cancelled = false
    setError('')
    setResults(null)
    setChosen(new Set())
    api
      .convertible(runId)
      .then((data) => !cancelled && setFiles(data))
      .catch((exc) => !cancelled && setError(exc.message))
    return () => {
      cancelled = true
    }
  }, [runId])

  const total = useMemo(
    () => GROUPS.reduce((sum, [key]) => sum + (files?.[key]?.length || 0), 0),
    [files],
  )

  function toggle(path, on) {
    setChosen((previous) => {
      const next = new Set(previous)
      if (on) next.add(path)
      else next.delete(path)
      return next
    })
  }

  function toggleGroup(key, on) {
    const paths = (files?.[key] || []).map((f) => f.path)
    setChosen((previous) => {
      const next = new Set(previous)
      paths.forEach((p) => (on ? next.add(p) : next.delete(p)))
      return next
    })
  }

  async function convert() {
    setBusy(true)
    setError('')
    try {
      const payload = { paths: [...chosen], charges }
      if (poseLimit !== 'all') payload.poses = Number(poseLimit)
      const data = await api.convertMol2(payload)
      setResults(data)
    } catch (exc) {
      setError(exc.message)
    } finally {
      setBusy(false)
    }
  }

  if (!runId) {
    return (
      <Empty title="No run open" icon="⇄">
        Open a run to convert its poses or receptor to SYBYL mol2.
      </Empty>
    )
  }
  if (!files && !error) return <Spinner label="Listing files…" />

  return (
    <div className="grid min-h-0 flex-1 grid-cols-1 gap-4 xl:grid-cols-[24rem_minmax(0,1fr)]">
      <div className="flex min-h-0 flex-col gap-4">
        {/* The score-and-contacts export used to head this page. It is a
            routine end to reading the ranked table, not a conversion
            job, so it now sits with the table it exports. */}
        <Panel
          title="Files"
          subtitle={`${chosen.size} of ${total} selected`}
          className="min-h-0"
          // A scrollable body with a real height, not flex-1: in this column
          // the flexible panel collapsed to a single row, so the file list
          // was unreachable and "Convert" stayed stuck at zero files.
          bodyClass="p-2 max-h-[30rem] min-h-[14rem] overflow-auto"
        >
          {GROUPS.map(([key, label, hint]) => {
            const group = files?.[key] || []
            if (group.length === 0) return null
            const allOn = group.every((f) => chosen.has(f.path))
            return (
              <div key={key} className="mb-3">
                <div className="flex items-center justify-between px-2">
                  <div className="min-w-0">
                    <p className="text-xs font-semibold text-ink-1">{label}</p>
                    <p className="text-2xs text-ink-2">{hint}</p>
                  </div>
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => toggleGroup(key, !allOn)}
                  >
                    {allOn ? 'None' : 'All'}
                  </Button>
                </div>
                <div className="mt-1">
                  {group.map((file) => (
                    <label
                      key={file.path}
                      className="flex cursor-pointer items-center gap-2 rounded-md px-2 py-1 hover:bg-surface-2"
                    >
                      <input
                        type="checkbox"
                        checked={chosen.has(file.path)}
                        onChange={(e) => toggle(file.path, e.target.checked)}
                        className="h-3.5 w-3.5 shrink-0 accent-[rgb(var(--accent))]"
                      />
                      <span className="min-w-0 flex-1 truncate font-mono text-2xs text-ink-1">
                        {file.name}
                      </span>
                      {!file.explicit_bonds && (
                        <span
                          className="shrink-0 text-2xs text-ink-3"
                          title="This format states no bond orders"
                        >
                          no bonds
                        </span>
                      )}
                    </label>
                  ))}
                </div>
              </div>
            )
          })}
        </Panel>

        <Panel title="Options">
          <div className="space-y-3">
            <Field label="Partial charges">
              <Select value={charges} onChange={(e) => setCharges(e.target.value)}>
                {CHARGE_CHOICES.map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </Select>
            </Field>

            <Field
              label="Poses per file"
              hint="A docked PDBQT holds every mode. Write them all, or just the best."
            >
              <Select value={poseLimit} onChange={(e) => setPoseLimit(e.target.value)}>
                <option value="all">All modes</option>
                <option value="1">Best mode only</option>
                <option value="3">Top 3</option>
                <option value="5">Top 5</option>
              </Select>
            </Field>

            <Button
              variant="primary"
              size="lg"
              className="w-full"
              disabled={busy || chosen.size === 0}
              onClick={convert}
            >
              {busy ? 'Converting…' : `Convert ${chosen.size} file${chosen.size === 1 ? '' : 's'}`}
            </Button>
          </div>
        </Panel>
      </div>

      <Panel
        title="Result"
        subtitle={
          results
            ? results.out_dir ||
              `Written into ${results.out_dirs?.length ?? 0} mol2/ folders, one beside each source`
            : 'Each file is written into a mol2/ folder beside itself'
        }
        className="min-h-0"
      >
        {error && (
          <Note tone="bad" className="mb-3">
            {error}
          </Note>
        )}

        {results && (results.out_dirs?.length || results.out_dir) && (
          <Note tone="good" className="mb-3">
            <span className="break-all">
              {results.out_dirs?.length === 1 || results.out_dir
                ? `Written to ${results.out_dirs?.[0] || results.out_dir}`
                : `Written to ${results.out_dirs.length} mol2 folders, one beside each source`}
            </span>
            <button
              type="button"
              onClick={() => reveal(results.out_dirs?.[0] || results.out_dir)}
              className="ml-2 whitespace-nowrap underline underline-offset-2"
            >
              Show in Finder
            </button>
          </Note>
        )}

        {!results && !error && (
          <Empty title="Nothing converted yet" icon="⇄">
            Each result reports whether its bond orders were known or guessed.
            Only the first kind is safe for anything that types atoms.
          </Empty>
        )}

        {results && (
          <div className="space-y-2">
            {results.results.map((record) => (
              <ConversionRow key={record.destination} record={record} />
            ))}
          </div>
        )}
      </Panel>
    </div>
  )
}

function ConversionRow({ record }) {
  const name = record.destination.split('/').pop()
  const failed = record.n_molecules === 0
  return (
    <div className="rounded-lg border border-line bg-surface-1 px-3 py-2">
      <div className="flex items-start justify-between gap-3">
        <p className="min-w-0 flex-1 truncate font-mono text-xs text-ink-1">{name}</p>
        {failed ? (
          <Verdict value="fail">failed</Verdict>
        ) : record.trustworthy_typing ? (
          <Verdict value="pass">bonds known</Verdict>
        ) : (
          <Verdict value="warn">bonds guessed</Verdict>
        )}
      </div>

      {!failed && (
        <p className="tnum mt-1 text-2xs text-ink-2">
          {record.n_molecules} molecule{record.n_molecules === 1 ? '' : 's'} ·{' '}
          {record.n_atoms} atoms · {record.n_bonds} bonds · hydrogens:{' '}
          {record.hydrogens} · charges: {record.charges}
        </p>
      )}

      <p className="mt-1 text-2xs leading-relaxed text-ink-2">
        {record.bond_source_text}
      </p>

      {record.warnings.map((warning) => (
        <p key={warning} className="mt-1 text-2xs leading-relaxed text-warn">
          {warning}
        </p>
      ))}
    </div>
  )
}
