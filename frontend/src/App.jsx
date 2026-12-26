import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { api, watchJob } from './api.js'
import { Button, Empty, Note, Panel, Spinner, Verdict, cx } from './components/ui.jsx'
import RunSetup from './components/RunSetup.jsx'
import JobConsole from './components/JobConsole.jsx'
import ResultsTable from './components/ResultsTable.jsx'
import Viewer3D from './components/Viewer3D.jsx'
import PosePanel from './components/PosePanel.jsx'
import Diagram2D from './components/Diagram2D.jsx'
import AdmetPanel from './components/AdmetPanel.jsx'
import DoctorPanel from './components/DoctorPanel.jsx'
import VariantPanel from './components/VariantPanel.jsx'

const WORKSPACE_TABS = [
  ['setup', 'Set up'],
  ['run', 'Run'],
  ['results', 'Results'],
  ['receptor', 'Receptor'],
  ['environment', 'Environment'],
]

const DETAIL_TABS = [
  ['poses', 'Binding modes'],
  ['diagram', '2D contacts'],
  ['admet', 'Properties'],
]

export default function App() {
  const [tab, setTab] = useState('setup')
  const [detailTab, setDetailTab] = useState('poses')
  const [job, setJob] = useState(null)
  const [runId, setRunId] = useState(null)
  const [runs, setRuns] = useState([])
  const [results, setResults] = useState(null)
  const [poses, setPoses] = useState(null)
  const [structures, setStructures] = useState(null)
  const [admet, setAdmet] = useState(null)
  const [variants, setVariants] = useState(null)
  const [variantsError, setVariantsError] = useState('')
  const [selected, setSelected] = useState(null)
  const [shownModes, setShownModes] = useState([1])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  const refreshRuns = useCallback(() => {
    api.listRuns().then((d) => setRuns(d.runs)).catch(() => {})
  }, [])

  useEffect(() => {
    refreshRuns()
  }, [refreshRuns])

  // Load everything a finished run produced.
  const openRun = useCallback(async (id) => {
    setLoading(true)
    setError('')
    setRunId(id)
    setSelected(null)
    setShownModes([1])
    setVariants(null)
    setVariantsError('')
    try {
      const [res, pos, str] = await Promise.all([
        api.results(id).catch(() => null),
        api.poses(id).catch(() => null),
        api.structures(id).catch(() => null),
      ])
      setResults(res)
      setPoses(pos)
      setStructures(str)
      // Profiling is slower and not needed to show the table, so it is
      // fetched after rather than blocking the first paint.
      api.admet(id).then(setAdmet).catch(() => setAdmet(null))
      api
        .variants(id)
        .then(setVariants)
        .catch((exc) => setVariantsError(exc.message))
      if (res?.rows?.length) setSelected(res.rows[0].ligand)
      setTab('results')
    } catch (exc) {
      setError(exc.message)
    } finally {
      setLoading(false)
    }
  }, [])

  function startRun(started) {
    setJob(started)
    setTab('run')
    watchJob(
      started.id,
      (snapshot) => {
        setJob((previous) => ({
          ...snapshot,
          log: [...(previous?.log || []), ...(snapshot.new_lines || [])],
        }))
      },
      (final) => {
        refreshRuns()
        if (final.status === 'succeeded') {
          openRun(final.outdir.split('/').pop())
        }
      },
    )
  }

  const running = job?.status === 'running' || job?.status === 'queued'

  const admetByName = useMemo(() => {
    if (!admet?.profiles) return null
    return Object.fromEntries(admet.profiles.map((p) => [p.name, p]))
  }, [admet])

  // The pose record whose name matches the selected table row. Table rows
  // use display names ("gefitinib [protomer 2/2]"); pose files use the
  // filesystem-safe form, so match on a normalised key.
  const selectedPoses = useMemo(() => {
    if (!poses?.ligands || !selected) return null
    const key = normalise(selected)
    return poses.ligands.find((l) => normalise(l.ligand) === key) || null
  }, [poses, selected])

  const selectedComparison = useMemo(() => {
    if (!poses?.comparisons || !selected) return null
    const key = normalise(selected)
    return poses.comparisons.find((c) => normalise(c.ligand) === key) || null
  }, [poses, selected])

  const selectedProfile = useMemo(() => {
    if (!admet?.profiles || !selected) return null
    const row = results?.rows?.find((r) => r.ligand === selected)
    const name = row?.compound || selected
    return (
      admet.profiles.find((p) => p.name === name) ||
      admet.profiles.find((p) => normalise(p.name) === normalise(selected)) ||
      null
    )
  }, [admet, selected, results])

  // Which pose files the 3D viewer should draw.
  const viewerPoses = useMemo(() => {
    if (!selectedPoses) return []
    return selectedPoses.modes
      .filter((m) => shownModes.includes(m.mode) && m.pose_file)
      .map((m) => ({
        path: m.pose_file,
        label: `${selected} · mode ${m.mode} · ${m.affinity?.toFixed(2)}`,
      }))
  }, [selectedPoses, shownModes, selected])

  const receptorPath = useMemo(() => {
    const files = structures?.receptor || []
    // The analysis copy carries explicit hydrogens and correct numbering,
    // which is what the residue labels in the diagrams refer to.
    const order = ['receptor_for_analysis_ordered.pdb', 'receptor_clean.pdb', 'receptor.pdbqt']
    for (const name of order) {
      const found = files.find((f) => f.name === name)
      if (found) return found.path
    }
    return files[0]?.path || null
  }, [structures])

  const contactResidues = useMemo(() => {
    if (!selectedComparison && !selected) return []
    return []
  }, [selectedComparison, selected])

  return (
    <div className="flex h-full flex-col bg-ink-900">
      <Header runs={runs} runId={runId} onOpenRun={openRun} job={job} />

      <main className="flex min-h-0 flex-1 gap-3 p-3">
        {/* Left column: what you are doing */}
        <div className="flex w-[26rem] shrink-0 flex-col gap-3">
          <nav className="flex gap-1 rounded-xl border border-ink-600/70 bg-ink-850/60 p-1">
            {WORKSPACE_TABS.map(([key, label]) => (
              <button
                key={key}
                type="button"
                onClick={() => setTab(key)}
                className={cx(
                  'flex-1 rounded-lg px-3 py-1.5 text-2xs font-medium transition-colors',
                  tab === key
                    ? 'bg-accent/15 text-accent-soft'
                    : 'text-slate-400 hover:bg-ink-700/50 hover:text-slate-200',
                )}
              >
                {label}
              </button>
            ))}
          </nav>

          <Panel className="min-h-0 flex-1">
            {tab === 'setup' && <RunSetup onStarted={startRun} busy={running} />}
            {tab === 'run' && (
              <JobConsole
                job={job}
                onCancel={(id) => api.cancelJob(id).catch((e) => setError(e.message))}
              />
            )}
            {tab === 'results' && (
              <ResultsSummary
                results={results}
                runId={runId}
                loading={loading}
                error={error}
              />
            )}
            {tab === 'receptor' && (
              <VariantPanel
                data={variants}
                loading={loading}
                error={variantsError}
              />
            )}
            {tab === 'environment' && <DoctorPanel />}
          </Panel>
        </div>

        {/* Centre: the structure */}
        <div className="flex min-w-0 flex-1 flex-col gap-3">
          <div className="min-h-0 flex-1">
            <Viewer3D
              receptorPath={receptorPath}
              poses={viewerPoses}
              crystalPath={structures?.crystal_ligand?.path}
              box={structures?.box}
              highlightResidues={contactResidues}
            />
          </div>

          <Panel
            className="h-[42%] min-h-[16rem]"
            title="Ranked compounds"
            subtitle={
              runId
                ? `${results?.rows?.length ?? 0} docked states · ${runId}`
                : 'No run open'
            }
          >
            {results?.rows ? (
              <ResultsTable
                rows={results.rows}
                columns={results.columns}
                selected={selected}
                onSelect={(name) => {
                  setSelected(name)
                  setShownModes([1])
                }}
                admetByName={admetByName}
              />
            ) : (
              <Empty title="Nothing docked yet" icon="▤">
                Start a run from the Set up tab, or open a previous run from the
                menu at the top right.
              </Empty>
            )}
          </Panel>
        </div>

        {/* Right: the selected compound */}
        <div className="flex w-[26rem] shrink-0 flex-col gap-3">
          <nav className="flex gap-1 rounded-xl border border-ink-600/70 bg-ink-850/60 p-1">
            {DETAIL_TABS.map(([key, label]) => (
              <button
                key={key}
                type="button"
                onClick={() => setDetailTab(key)}
                className={cx(
                  'flex-1 rounded-lg px-3 py-1.5 text-2xs font-medium transition-colors',
                  detailTab === key
                    ? 'bg-accent/15 text-accent-soft'
                    : 'text-slate-400 hover:bg-ink-700/50 hover:text-slate-200',
                )}
              >
                {label}
              </button>
            ))}
          </nav>

          <Panel
            className="min-h-0 flex-1"
            title={selected || 'No compound selected'}
            subtitle={selected ? 'from the ranked table' : undefined}
          >
            {detailTab === 'poses' && (
              <PosePanel
                ligand={selectedPoses}
                comparison={selectedComparison}
                selectedModes={shownModes}
                onToggleMode={(mode) =>
                  setShownModes((current) =>
                    current.includes(mode)
                      ? current.filter((m) => m !== mode)
                      : [...current, mode],
                  )
                }
              />
            )}
            {detailTab === 'diagram' && (
              <Diagram2D
                runId={runId}
                ligand={selectedPoses?.ligand || selected}
                pose={shownModes[0] || 1}
              />
            )}
            {detailTab === 'admet' && (
              <AdmetPanel profile={selectedProfile} caveats={admet?.caveats} />
            )}
          </Panel>
        </div>
      </main>
    </div>
  )
}

// Match a table row to its pose record.
//
// The two sources spell the same ligand differently: the results table uses
// the display name the pipeline assigns ("gefitinib [protomer 2/2]") while
// pose files use a filesystem-safe form ("gefitinib_protomer2of2"). Folding
// "2of2" to "22" before stripping punctuation makes both collapse to the
// same key, which a plain alphanumeric strip does not.
function normalise(name) {
  return String(name)
    .toLowerCase()
    .replace(/(\d+)\s*of\s*(\d+)/g, '$1$2')
    .replace(/[^a-z0-9]+/g, '')
}

function Header({ runs, runId, onOpenRun, job }) {
  const [open, setOpen] = useState(false)
  return (
    <header className="flex shrink-0 items-center justify-between gap-4 border-b border-ink-600/60 px-4 py-2.5">
      <div className="flex items-baseline gap-3">
        <h1 className="font-mono text-sm font-semibold tracking-tight text-slate-100">
          vinakit
        </h1>
        <span className="text-2xs text-slate-500">
          AutoDock Vina workflow
        </span>
      </div>

      <div className="flex items-center gap-3">
        {job && (
          <span className="flex items-center gap-1.5 text-2xs text-slate-400">
            <span
              className={cx(
                'h-1.5 w-1.5 rounded-full',
                job.status === 'running'
                  ? 'animate-pulse bg-accent'
                  : job.status === 'succeeded'
                    ? 'bg-good'
                    : job.status === 'failed'
                      ? 'bg-bad'
                      : 'bg-slate-500',
              )}
            />
            {job.label} · {job.status}
          </span>
        )}
        <div className="relative">
          <Button onClick={() => setOpen((v) => !v)}>
            {runId ? <span className="font-mono">{runId}</span> : 'Open a run'} ▾
          </Button>
          {open && (
            <div className="absolute right-0 z-50 mt-1 max-h-80 w-80 overflow-auto rounded-xl border border-ink-600 bg-ink-800 p-1 shadow-xl">
              {runs.length === 0 && (
                <p className="px-3 py-3 text-2xs text-slate-500">No runs yet.</p>
              )}
              {runs.map((run) => (
                <button
                  key={run.id}
                  type="button"
                  onClick={() => {
                    setOpen(false)
                    onOpenRun(run.id)
                  }}
                  className="flex w-full items-center justify-between gap-2 rounded-lg px-3 py-2 text-left hover:bg-ink-700"
                >
                  <span className="truncate font-mono text-2xs text-slate-200">
                    {run.id}
                  </span>
                  {run.has_results ? (
                    <Verdict value="pass">results</Verdict>
                  ) : (
                    <span className="text-2xs text-slate-600">incomplete</span>
                  )}
                </button>
              ))}
            </div>
          )}
        </div>
      </div>
    </header>
  )
}

function ResultsSummary({ results, runId, loading, error }) {
  if (loading) return <Spinner label="Opening run" />
  if (error) return <Note tone="bad">{error}</Note>
  if (!results) {
    return (
      <Empty title="No run open" icon="▤">
        Finish a run, or open an earlier one, to read its report here.
      </Empty>
    )
  }
  return (
    <div className="space-y-3">
      <Note tone="info">
        This report is also written to <span className="font-mono">summary.txt</span> in
        the run directory, together with the exact configuration used.
      </Note>
      <pre className="whitespace-pre-wrap break-words font-mono text-2xs leading-relaxed text-slate-400">
        {results.summary || 'No summary was written for this run.'}
      </pre>
    </div>
  )
}
