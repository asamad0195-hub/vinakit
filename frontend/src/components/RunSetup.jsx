import React, { useRef, useState } from 'react'
import { api } from '../api.js'
import { Button, Field, Input, Note, Select, Textarea } from './ui.jsx'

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
  const [pdbId, setPdbId] = useState('1M17')
  const [receptorPath, setReceptorPath] = useState('')
  const [receptorName, setReceptorName] = useState('')
  const [ligands, setLigands] = useState(EXAMPLE)
  const [exhaustiveness, setExhaustiveness] = useState(16)
  const [ph, setPh] = useState(7.4)
  const [numModes, setNumModes] = useState(9)
  const [siteLigand, setSiteLigand] = useState('')
  const [advanced, setAdvanced] = useState(false)
  const [error, setError] = useState('')
  const fileRef = useRef(null)
  const ligandFileRef = useRef(null)

  async function uploadReceptor(event) {
    const file = event.target.files?.[0]
    if (!file) return
    try {
      const result = await api.upload(file)
      setReceptorPath(result.path)
      setReceptorName(result.name)
      setPdbId('')
    } catch (exc) {
      setError(exc.message)
    }
  }

  async function uploadLigands(event) {
    const file = event.target.files?.[0]
    if (!file) return
    try {
      const text = await file.text()
      setLigands(text.trim())
    } catch (exc) {
      setError(exc.message)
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
      if (receptorPath) {
        payload.receptor_path = receptorPath
        payload.name = receptorName.replace(/\.[^.]+$/, '')
      } else {
        payload.pdb_id = pdbId.trim()
        payload.name = pdbId.trim()
      }
      if (siteLigand.trim()) payload.site_ligand = siteLigand.trim()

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

  return (
    <div className="space-y-4">
      <Field
        label="Receptor"
        hint="A PDB identifier is fetched and prepared automatically. Upload a file to use a structure of your own."
      >
        <div className="flex gap-2">
          <Input
            value={pdbId}
            placeholder="e.g. 1M17"
            onChange={(e) => {
              setPdbId(e.target.value)
              setReceptorPath('')
              setReceptorName('')
            }}
            className="font-mono uppercase"
          />
          <Button onClick={() => fileRef.current?.click()}>Upload</Button>
          <input
            ref={fileRef}
            type="file"
            accept=".pdb,.cif,.ent,.pdbqt"
            onChange={uploadReceptor}
            className="hidden"
          />
        </div>
        {receptorPath && (
          <p className="mt-1.5 font-mono text-2xs text-accent-soft">{receptorName}</p>
        )}
      </Field>

      <Field
        label={`Ligand library — ${ligandCount} compound${ligandCount === 1 ? '' : 's'}`}
        hint="One per line: SMILES, then a tab or space, then a name. Salts are stripped and protonation states enumerated at the chosen pH."
      >
        <Textarea
          rows={7}
          value={ligands}
          onChange={(e) => setLigands(e.target.value)}
          spellCheck={false}
        />
        <div className="mt-2 flex gap-2">
          <Button onClick={() => ligandFileRef.current?.click()}>Load .smi or .sdf</Button>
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
      </Field>

      <div className="grid gap-3 sm:grid-cols-2">
        <Field
          label="Exhaustiveness"
          hint="Monte Carlo runs per ligand. 8 is Vina's default; 16–24 is appropriate for a screen."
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
        <Field label="pH" hint="Used for both receptor and ligand protonation.">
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
        className="text-2xs font-medium uppercase tracking-wider text-slate-500 hover:text-accent-soft"
      >
        {advanced ? '▾' : '▸'} Advanced
      </button>

      {advanced && (
        <div className="grid gap-3 rounded-xl border border-ink-600/60 bg-ink-900/40 p-3 sm:grid-cols-2">
          <Field
            label="Binding site ligand"
            hint="Residue name of the co-crystal ligand that marks the pocket. Left blank, the pipeline chooses and logs which."
          >
            <Input
              value={siteLigand}
              placeholder="auto"
              onChange={(e) => setSiteLigand(e.target.value)}
              className="font-mono uppercase"
            />
          </Field>
          <Field label="Binding modes" hint="How many conformations Vina reports per ligand.">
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

      {error && <Note tone="bad">{error}</Note>}

      <Note tone="info">
        The app runs non-interactively, so every choice the pipeline would
        otherwise ask about is taken at its documented default and recorded as
        a decision you can read back. Site selection is the exception: with no
        bound ligand and no site given, the run stops rather than quietly
        docking against the whole protein.
      </Note>

      <Button
        variant="primary"
        onClick={start}
        disabled={busy || (!pdbId.trim() && !receptorPath) || ligandCount === 0}
        className="w-full justify-center py-2.5 text-sm"
      >
        {busy ? 'A run is in progress' : `Dock ${ligandCount} compound${ligandCount === 1 ? '' : 's'}`}
      </Button>
    </div>
  )
}
