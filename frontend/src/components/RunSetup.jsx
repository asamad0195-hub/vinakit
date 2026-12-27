import React, { useRef, useState } from 'react'
import { api } from '../api.js'
import { Button, Checkbox, Field, Input, Note, Panel, Select, Textarea } from './ui.jsx'
import StructurePicker from './StructurePicker.jsx'
import Viewer3D from './Viewer3D.jsx'
import useSitePreview from '../useSitePreview.js'

// Turn the site chooser's state into the fields the API expects. Only the
// chosen mode's fields are sent: passing several would let the pipeline
// silently prefer one over another.
function sitePayload(site) {
  if (!site) return {}
  if (site.mode === 'ligand' && site.ligand) {
    return { site_ligand: site.ligand }
  }
  if (site.mode === 'residues' && site.residues?.trim()) {
    return {
      site_residues: site.residues
        .split(',')
        .map((r) => r.trim())
        .filter(Boolean),
    }
  }
  if (site.mode === 'box') {
    const centre = (site.center || []).map(Number)
    const size = (site.size || []).map(Number)
    const complete = (a) => a.length === 3 && a.every((v) => Number.isFinite(v))
    const out = {}
    if (complete(centre)) out.box_center = centre
    if (complete(size)) out.box_size = size
    return out
  }
  if (site.mode === 'blind') return { blind: true }
  return {}
}

// Whether the chosen mode is actually filled in. The pipeline refuses to
// guess a site, so catching it here beats failing after receptor prep.
function siteReady(site) {
  if (!site) return false
  if (site.mode === 'ligand') return Boolean(site.ligand)
  if (site.mode === 'residues') return Boolean(site.residues?.trim())
  if (site.mode === 'box') {
    const payload = sitePayload(site)
    return Boolean(payload.box_center && payload.box_size)
  }
  return site.mode === 'blind'
}

const EXAMPLE = `C#Cc1cccc(Nc2ncnc3cc(OCCOC)c(OCCOC)cc23)c1\terlotinib
COc1cc2ncnc(Nc3ccc(F)c(Cl)c3)c2cc1OCCCN1CCOCC1\tgefitinib
CC(=O)Oc1ccccc1C(=O)O\taspirin
CN1C=NC2=C1C(=O)N(C)C(=O)N2C\tcaffeine`

/**
 * Starting a run.
 *
 * Only the fields that change the science are exposed by default. The rest
 * stay behind "advanced" with their defaults shown, because a form that
 * presents forty equal-looking boxes invites changing one at random.
 */
export default function RunSetup({ onStarted, busy }) {
  const [receptor, setReceptor] = useState(null)
  const [ligands, setLigands] = useState(EXAMPLE)
  const [exhaustiveness, setExhaustiveness] = useState(16)
  const [ph, setPh] = useState(7.4)
  const [numModes, setNumModes] = useState(9)
  const [advanced, setAdvanced] = useState(false)
  // Off by default. It adds docking time, needs the network, and changes
  // the box size, so it is a choice rather than something that happens.
  const [useReferences, setUseReferences] = useState(false)
  const [nReferences, setNReferences] = useState(5)
  const [error, setError] = useState('')
  const ligandFileRef = useRef(null)

  async function uploadLigands(event) {
    const file = event.target.files?.[0]
    if (!file) return
    try {
      const text = await file.text()
      setLigands(text.trim())
    } catch (exc) {
      setError(exc.message)
    } finally {
      event.target.value = ''
    }
  }

  async function start() {
    setError('')
    try {
      const payload = {
        ligands_text: ligands,
        exhaustiveness: Number(exhaustiveness),
        reference_ligands: useReferences ? Number(nReferences) : 0,
        num_modes: Number(numModes),
        ph: Number(ph),
      }
      if (receptor?.kind === 'pdb') {
        // The entry is already downloaded and cached, so hand over the file
        // rather than the ID: the run then uses exactly what was inspected.
        payload.receptor_path = receptor.path
        payload.name = receptor.info.pdb_id
      } else if (receptor?.kind === 'file') {
        payload.receptor_path = receptor.path
        payload.name = receptor.name.replace(/\.[^.]+$/, '')
      }

      Object.assign(payload, sitePayload(receptor?.site))

      const job = await api.startScreen(payload)
      onStarted?.(job)
    } catch (exc) {
      setError(exc.message)
    }
  }

  const ligandCount = ligands
    .split('\n')
    .map((l) => l.trim())
    .filter((l) => l && !l.startsWith('#')).length

  const hasSite = siteReady(receptor?.site)
  const ready = Boolean(receptor?.path) && ligandCount > 0 && hasSite

  // The box the current site choice would produce, recomputed as it is
  // edited, so that it can be drawn over the structure before anything is
  // submitted.
  const { preview, pending } = useSitePreview(receptor?.path, receptor?.site)
  const previewBox = preview?.ok ? preview.box : undefined
  const previewResidues = preview?.ok ? (preview.site_residues || []).slice(0, 40) : []

  return (
    <div className="mx-auto grid w-full max-w-6xl gap-4 lg:grid-cols-2">
      <Panel title="1 · Receptor" subtitle="What you are docking into">
        <StructurePicker
          value={receptor}
          onChange={setReceptor}
          preview={preview}
          pending={pending}
        />
      </Panel>

      <div className="flex flex-col gap-4">
        {/*
          The structure, visible while the site is being chosen.
          Fetching a protein and then picking a pocket from a text form
          meant never seeing what was being docked into; the box drawn
          here is the same one the run will use.
        */}
        <Panel
          title="Preview"
          subtitle={
            receptor?.path
              ? 'The structure, with the search box as chosen'
              : 'Fetch or upload a structure to see it here'
          }
          bodyClass="p-0"
        >
          <div className="h-[22rem]">
            <Viewer3D
              receptorPath={receptor?.path}
              box={previewBox}
              highlightResidues={previewResidues}
              title={receptor?.info?.pdb_id || receptor?.name || 'structure'}
              emptyHint="Fetch a PDB entry or a UniProt model, or upload a file, and it appears here."
              compact
            />
          </div>
        </Panel>

        <Panel
          title="2 · Ligands"
          subtitle={`${ligandCount} compound${ligandCount === 1 ? '' : 's'}`}
        >
          <Field hint="One per line: SMILES, then a tab or space, then a name. Salts are stripped and protonation states enumerated at the chosen pH.">
            <Textarea
              rows={7}
              value={ligands}
              onChange={(e) => setLigands(e.target.value)}
              spellCheck={false}
            />
          </Field>
          <PubchemLookup onResolved={(lines) =>
            setLigands((current) =>
              current.trim() ? `${current.replace(/\s+$/, '')}\n${lines}` : lines,
            )
          } />

          <div className="mt-2 flex gap-2">
            <Button onClick={() => ligandFileRef.current?.click()}>
              Load .smi or .sdf
            </Button>
            <Button variant="ghost" onClick={() => setLigands(EXAMPLE)}>
              Reset to example
            </Button>
            <input
              ref={ligandFileRef}
              type="file"
              accept=".smi,.smiles,.txt,.ism,.sdf"
              onChange={uploadLigands}
              className="hidden"
            />
          </div>
        </Panel>

        <Panel title="3 · Settings" subtitle="Defaults are the documented ones">
          <div className="grid gap-3 sm:grid-cols-2">
            <Field
              label="Exhaustiveness"
              hint="Monte Carlo runs per ligand. 8 is Vina's default; 16–24 suits a screen."
            >
              <Select
                value={exhaustiveness}
                onChange={(e) => setExhaustiveness(e.target.value)}
              >
                <option value={8}>8 — quick look</option>
                <option value={16}>16 — screening</option>
                <option value={24}>24 — careful</option>
                <option value={32}>32 — thorough, slow</option>
              </Select>
            </Field>
            <Field label="pH" hint="Used for receptor and ligand protonation.">
              <Input
                type="number"
                step="0.1"
                value={ph}
                onChange={(e) => setPh(e.target.value)}
                className="tnum"
              />
            </Field>
          </div>

          <button
            type="button"
            onClick={() => setAdvanced((v) => !v)}
            className="mt-3 text-xs font-medium text-ink-2 hover:text-accent-strong"
          >
            {advanced ? '▾' : '▸'} Advanced
          </button>

          {advanced && (
            <div className="mt-2 grid gap-3 rounded-xl border border-line bg-surface-2 p-3">
              <Field
                label="Binding modes"
                hint="How many conformations Vina reports per ligand."
              >
                <Input
                  type="number"
                  min="1"
                  max="20"
                  value={numModes}
                  onChange={(e) => setNumModes(e.target.value)}
                  className="tnum"
                />
              </Field>

              <div className="border-t border-line pt-3">
                <Checkbox
                  checked={useReferences}
                  onChange={() => setUseReferences((on) => !on)}
                  label="Dock known binders as controls"
                />
                <p className="mt-1 text-2xs leading-relaxed text-ink-2">
                  Compounds crystallised in this same target in other PDB
                  entries, docked alongside your library. They show whether
                  the setup recovers binders at all, and where your
                  compounds sit against chemistry that already works.
                </p>

                {useReferences && (
                  <>
                    <Field
                      label="How many"
                      hint="Most frequently crystallised first."
                      className="mt-2"
                    >
                      <Input
                        type="number"
                        min="1"
                        max="25"
                        value={nReferences}
                        onChange={(e) => setNReferences(e.target.value)}
                        className="tnum"
                      />
                    </Field>
                    <Note className="mt-2">
                      They are known <em>binders</em>, not compounds of
                      known potency — the PDB carries no affinity data.
                      Each was solved in its own structure, so docking it
                      here is cross-docking and scores worse than
                      redocking. And a bulky control grows the search box,
                      which can shift your own compounds' scores, so
                      compare only within one run.
                    </Note>
                  </>
                )}
              </div>
            </div>
          )}

          {error && <Note tone="bad" className="mt-3">{error}</Note>}

          <Note tone="plain" className="mt-3">
            The app runs non-interactively, so every choice the pipeline would
            otherwise ask about is taken at its documented default and recorded
            as a decision you can read back. Site selection is the exception:
            with no bound ligand and no site given, the run stops rather than
            quietly docking against the whole protein.
          </Note>

          <Button
            variant="primary"
            size="lg"
            onClick={start}
            disabled={busy || !ready}
            className="mt-3 w-full"
          >
            {busy
              ? 'A run is in progress'
              : !receptor?.path
                ? 'Choose a receptor first'
                : !hasSite
                  ? 'Choose a binding site'
                  : `Dock ${ligandCount} compound${ligandCount === 1 ? '' : 's'}`}
          </Button>
        </Panel>
      </div>
    </div>
  )
}

/**
 * Compounds by name, from PubChem.
 *
 * The toolkit has resolved names and CIDs since the CLI's `fetch`
 * command, but the window offered no way to use it: anyone working here
 * had to find a SMILES string somewhere else and paste it in, for
 * compounds the toolkit could already look up.
 *
 * What comes back is appended as SMILES lines rather than replacing the
 * box, because a lookup is usually an addition to a library being built
 * up, not a new library.
 */
function PubchemLookup({ onResolved }) {
  const [query, setQuery] = useState('')
  const [busy, setBusy] = useState(false)
  const [report, setReport] = useState(null)
  const [error, setError] = useState('')

  async function run() {
    const queries = query
      .split(/[\n,]/)
      .map((q) => q.trim())
      .filter(Boolean)
    if (!queries.length) return

    setBusy(true)
    setError('')
    setReport(null)
    try {
      const data = await api.resolvePubchem(queries)
      const lines = data.found
        .filter((c) => c.smiles)
        // The name goes on the line so the run's tables carry it, rather
        // than a bare SMILES nobody can read back.
        .map((c) => `${c.smiles}\t${c.name.replace(/\s+/g, '_')}`)
        .join('\n')
      if (lines) onResolved(lines)
      setReport(data)
      if (data.found.length) setQuery('')
    } catch (exc) {
      setError(exc.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="mt-2 rounded-lg border border-line bg-surface-2 p-2.5">
      <p className="mb-1.5 text-2xs font-semibold text-ink-1">
        Or look them up by name
      </p>
      <div className="flex gap-2">
        <Input
          value={query}
          placeholder="imatinib, osimertinib, 2244"
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') run()
          }}
        />
        <Button onClick={run} disabled={busy || !query.trim()}>
          {busy ? 'Looking up…' : 'PubChem'}
        </Button>
      </div>
      <p className="mt-1 text-2xs text-ink-2">
        Names, synonyms or CIDs, separated by commas. Each one found is
        appended above as a SMILES line.
      </p>

      {error && <Note tone="bad" className="mt-2">{error}</Note>}

      {report && (
        <div className="mt-2 space-y-1">
          {report.found.map((c) => (
            <p key={c.cid} className="text-2xs text-ink-2">
              <span className="font-medium text-good">added</span>{' '}
              <span className="font-mono text-ink-1">{c.name}</span> · CID {c.cid}
              {c.formula ? ` · ${c.formula}` : ''}
            </p>
          ))}
          {report.failed.map((f) => (
            <p key={f.query} className="text-2xs text-bad">
              {f.query}: {f.reason}
            </p>
          ))}
        </div>
      )}
    </div>
  )
}
