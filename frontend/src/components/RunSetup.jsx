import React, { useRef, useState } from 'react'
import { api } from '../api.js'
import { Button, Field, Input, Note, Panel, Select, Textarea } from './ui.jsx'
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
