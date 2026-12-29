import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { api, watchJob } from './api.js'
import {
  Button,
  Chevron,
  Disclosure,
  Empty,
  Fold,
  Input,
  Lightbox,
  Note,
  Panel,
  Spinner,
  Verdict,
  cx,
} from './components/ui.jsx'
import Palette from './components/Palette.jsx'
import CompoundRail from './components/CompoundRail.jsx'
import RunSetup from './components/RunSetup.jsx'
import JobConsole from './components/JobConsole.jsx'
import ResultsTable from './components/ResultsTable.jsx'
import Viewer3D from './components/Viewer3D.jsx'
import PosePanel from './components/PosePanel.jsx'
import Diagram2D from './components/Diagram2D.jsx'
import AdmetPanel from './components/AdmetPanel.jsx'
import DoctorPanel from './components/DoctorPanel.jsx'
import UpdatePanel from './components/UpdatePanel.jsx'
import AnalysisPage from './components/AnalysisPage.jsx'
import ConvertPanel, { ContactsExport } from './components/ConvertPanel.jsx'

/*
 * One page at a time.
 *
 * The previous layout put the setup form, a 3D viewer, the ranked table and
 * three detail panels on screen together in three columns. Everything was
 * visible and nothing was prominent, so each pane got a fraction of the
 * window and none of them were comfortable. These are sequential tasks --
 * set up, watch, read, draw, export -- so they are now sequential pages,
 * each with the whole window.
 */

/**
 * The sidebar, in three groups.
 *
 * It used to be eight items in one flat list, which read as eight peers
 * and was not: two of them are a workflow you move through, four were
 * views of a finished run, one is the installation. On a fresh start five
 * of the eight said "Open a run first", so the list opened by advertising
 * mostly dead ends with no visible reason.
 *
 * Grouping them says why. The middle group is empty of meaning until a
 * run is open, and now looks it, as a group, under a heading that names
 * what the group is for.
 *
 * Two pages left the list entirely. Properties became a tab beside the
 * structure it describes -- reading a compound's logP used to mean
 * navigating away from its pose and back. Receptor check was a single
 * panel restating a line the methods paragraph already carries, so it
 * moved in with the rest of the run's provenance.
 */
const PAGES = [
  ['setup', 'Set up', 'Choose a receptor and a library', ''],
  ['run', 'Progress', 'What the pipeline did, step by step', ''],
  ['results', 'Compounds', 'Ranked table, poses, contacts and properties', 'This run'],
  ['analysis', 'Manuscript', 'Methods, references, figures and provenance', ''],
  ['export', 'Export', 'Pose files and format conversion', ''],
  ['environment', 'Environment', 'Backends, and updates to the app', 'Installation'],
]

const DETAIL_TABS = [
  ['poses', 'Binding modes'],
  ['diagram', '2D contacts'],
  ['properties', 'Properties'],
]

export default function App() {
  const [page, setPage] = useState('setup')
  // The rail's state outlives a reload: somebody who collapses it wants it
  // collapsed, not collapsed until they next open the app.
  const [railCollapsed, setRailCollapsed] = useState(
    () => localStorage.getItem('vinakit.rail') === 'collapsed',
  )
  const [paletteOpen, setPaletteOpen] = useState(false)

  useEffect(() => {
    localStorage.setItem(
      'vinakit.rail',
      railCollapsed ? 'collapsed' : 'open',
    )
  }, [railCollapsed])
  const [detailTab, setDetailTab] = useState('poses')
  const [theme, setTheme] = useState(
    () => localStorage.getItem('vinakit-theme') || 'light',
  )
  const [job, setJob] = useState(null)
  const [runId, setRunId] = useState(null)
  const [runs, setRuns] = useState([])
  const [results, setResults] = useState(null)
  const [poses, setPoses] = useState(null)
  const [structures, setStructures] = useState(null)
  const [admet, setAdmet] = useState(null)
  // Compounds whose best pose is overlaid for comparison. Empty means the
  // viewer is showing one compound's modes instead.
  const [compareNames, setCompareNames] = useState([])
  const [variants, setVariants] = useState(null)
  const [variantsError, setVariantsError] = useState('')
  const [selected, setSelected] = useState(null)
  const [shownModes, setShownModes] = useState([1])
  const [loading, setLoading] = useState(false)
  // Tracked apart from `loading`, which now gates only the ranked table.
  // The pose analysis is the slow read, and the panels that need it say
  // so themselves rather than holding up the whole page.
  const [posesLoading, setPosesLoading] = useState(false)
  const [runLog, setRunLog] = useState(null)
  const [error, setError] = useState('')

  useEffect(() => {
    document.documentElement.classList.toggle('dark', theme === 'dark')
    localStorage.setItem('vinakit-theme', theme)
  }, [theme])

  const refreshRuns = useCallback(() => {
    api.listRuns().then((d) => setRuns(d.runs)).catch(() => {})
  }, [])

  useEffect(() => {
    refreshRuns()
  }, [refreshRuns])

  /**
   * Open a finished run, showing each part as it arrives.
   *
   * This used to await the ranked table, the pose analysis and the
   * structures together and paint nothing until all three had landed.
   * Measured on a five-compound run: the table answers in 3 ms, the
   * structures in 4 ms, the profiles in 16 ms -- and the pose analysis in
   * 9.7 seconds, because it reads and compares every mode of every
   * compound. So the whole window sat on a spinner for ten seconds
   * waiting for the one thing that was not needed to draw the first
   * screen.
   *
   * Now the table paints as soon as it is read and everything else fills
   * in behind its own indicator. Nothing is fetched that was not fetched
   * before; it is only no longer gated on the slowest of them.
   */
  const openRun = useCallback(async (id) => {
    setLoading(true)
    setError('')
    setRunId(id)
    // Go to the results page now, not when loading finishes. Switching
    // pages at the end would drag you off whatever you had navigated to
    // in the meantime.
    setPage('results')
    setSelected(null)
    setShownModes([1])
    setCompareNames([])
    // Cleared rather than left standing: the previous run's poses beside
    // this run's table would be a quietly wrong screen, not an empty one.
    setResults(null)
    setPoses(null)
    setStructures(null)
    setAdmet(null)
    setRunLog(null)
    setVariants(null)
    setVariantsError('')
    setPosesLoading(true)

    try {
      const res = await api.results(id)
      setResults(res)
      if (res?.rows?.length) setSelected(res.rows[0].ligand)
    } catch (exc) {
      setError(exc.message)
    } finally {
      setLoading(false)
    }

    api.structures(id).then(setStructures).catch(() => setStructures(null))
    api.admet(id).then(setAdmet).catch(() => setAdmet(null))
    api.runLog(id).then(setRunLog).catch(() => setRunLog(null))
    api
      .variants(id)
      .then(setVariants)
      .catch((exc) => setVariantsError(exc.message))
    api
      .poses(id)
      .then(setPoses)
      .catch(() => setPoses(null))
      .finally(() => setPosesLoading(false))
  }, [])

  function startRun(started) {
    setJob(started)
    setPage('run')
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

  /**
   * What the palette can reach.
   *
   * Compounds are included only when a run is open, because an entry that
   * opens nothing is worse than an absent one: it teaches that the palette
   * is unreliable. Pages that need a run carry `disabled`, which keeps them
   * out of the list and out of the count rather than offering a dead row.
   */
  const paletteItems = useMemo(() => {
    const needsRun = new Set(['results', 'analysis', 'export'])
    const items = []

    for (const [key, label, hint] of PAGES) {
      items.push({
        id: `page:${key}`,
        group: 'Go to',
        label,
        keywords: hint,
        hint: needsRun.has(key) && !runId ? 'needs a run' : '',
        disabled: needsRun.has(key) && !runId,
        run: () => setPage(key),
      })
    }

    for (const entry of runs) {
      items.push({
        id: `run:${entry.id}`,
        group: 'Runs',
        label: entry.id,
        keywords: 'run open workspace',
        hint: entry.id === runId ? 'open' : '',
        run: () => openRun(entry.id),
      })
    }

    for (const row of results?.rows || []) {
      const affinity = Number(row.affinity_kcal_mol)
      items.push({
        id: `cmp:${row.ligand}`,
        group: 'Compounds',
        label: row.ligand,
        badge: Number.isFinite(affinity) ? affinity.toFixed(1) : '',
        keywords: row.compound || '',
        run: () => {
          setPage('results')
          setSelected(row.ligand)
        },
      })
    }

    items.push(
      {
        id: 'act:theme',
        group: 'View',
        label: theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode',
        keywords: 'theme dark light appearance contrast',
        run: () => setTheme((t) => (t === 'dark' ? 'light' : 'dark')),
      },
      {
        id: 'act:rail',
        group: 'View',
        label: railCollapsed ? 'Expand the sidebar' : 'Collapse the sidebar',
        keywords: 'sidebar rail navigation collapse hide',
        run: () => setRailCollapsed((v) => !v),
      },
    )

    for (const [key, label] of DETAIL_TABS) {
      items.push({
        id: `tab:${key}`,
        group: 'View',
        label,
        keywords: 'tab panel detail',
        disabled: !runId,
        run: () => {
          setPage('results')
          setDetailTab(key)
        },
      })
    }

    return items
  }, [runs, runId, results, theme, railCollapsed, openRun])

  /**
   * The global keys.
   *
   * Guarded on the event target: a screen with a SMILES box and a filter
   * field must not steal "/" or a bare letter from someone typing into
   * them. Only the modified chords work everywhere.
   */
  useEffect(() => {
    const onKey = (event) => {
      const target = event.target
      const typing =
        target instanceof HTMLElement &&
        (target.tagName === 'INPUT' ||
          target.tagName === 'TEXTAREA' ||
          target.tagName === 'SELECT' ||
          target.isContentEditable)

      const chord = event.metaKey || event.ctrlKey
      if (chord && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        setPaletteOpen((v) => !v)
        return
      }
      if (chord && event.key === '\\') {
        event.preventDefault()
        setRailCollapsed((v) => !v)
        return
      }
      if (typing) return
      if (event.key === '/') {
        event.preventDefault()
        setPaletteOpen(true)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])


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
  //
  // Two modes. Normally the chosen compound's binding modes, each one
  // toggled on or off. In compare mode the *best* pose of several
  // compounds instead, which is the question "where do these bind
  // relative to each other" rather than "how sure is the search about
  // this one".
  const viewerPoses = useMemo(() => {
    if (compareNames.length) {
      const wanted = new Set(compareNames.map(normalise))
      return (poses?.ligands || [])
        .filter((l) => wanted.has(normalise(l.ligand)))
        .map((l) => {
          const best = (l.modes || []).find((m) => m.pose_file)
          if (!best) return null
          return {
            path: best.pose_file,
            label: `${l.ligand} · best · ${best.affinity?.toFixed(2)}`,
          }
        })
        .filter(Boolean)
    }
    if (!selectedPoses) return []
    return selectedPoses.modes
      .filter((m) => shownModes.includes(m.mode) && m.pose_file)
      .map((m) => ({
        path: m.pose_file,
        label: `${selected} · mode ${m.mode} · ${m.affinity?.toFixed(2)}`,
      }))
  }, [selectedPoses, shownModes, selected, compareNames, poses])

  const receptorPath = useMemo(() => {
    const files = structures?.receptor || []
    // The analysis copy carries explicit hydrogens and correct numbering,
    // which is what the residue labels in the diagrams refer to.
    const order = [
      'receptor_for_analysis_ordered.pdb',
      'receptor_clean.pdb',
      'receptor.pdbqt',
    ]
    for (const name of order) {
      const found = files.find((f) => f.name === name)
      if (found) return found.path
    }
    return files[0]?.path || null
  }, [structures])

  return (
    <div className="flex h-full flex-col bg-surface-0">
      <Palette
        open={paletteOpen}
        onClose={() => setPaletteOpen(false)}
        items={paletteItems}
      />
      <Header
        onOpenPalette={() => setPaletteOpen(true)}
        runs={runs}
        runId={runId}
        onOpenRun={openRun}
        job={job}
        theme={theme}
        onToggleTheme={() => setTheme((t) => (t === 'dark' ? 'light' : 'dark'))}
      />

      <div className="flex min-h-0 flex-1">
        <Sidebar
          page={page}
          setPage={setPage}
          runId={runId}
          running={running}
          collapsed={railCollapsed}
          onToggle={() => setRailCollapsed((v) => !v)}
        />

        <main className="flex min-h-0 flex-1 flex-col overflow-auto p-4">
          {page === 'setup' && <RunSetup onStarted={startRun} busy={running} />}

          {page === 'run' && (
            <Panel
              title={job ? 'Job' : 'What this run did'}
              subtitle={
                job
                  ? `${job.label} · ${job.status}`
                  : runLog?.ok
                    ? `${runId} · ${runLog.name}`
                    : 'Nothing running'
              }
              className="min-h-0 flex-1"
            >
              {job ? (
                <JobConsole
                  job={job}
                  onCancel={(id) =>
                    api.cancelJob(id).catch((e) => setError(e.message))
                  }
                />
              ) : (
                <StoredLog log={runLog} runId={runId} />
              )}
            </Panel>
          )}

          {page === 'results' && (
            <ResultsPage
              runId={runId}
              results={results}
              loading={loading}
              error={error}
              selected={selected}
              onSelect={(name) => {
                setSelected(name)
                setShownModes([1])
              }}
              admetByName={admetByName}
              receptorPath={receptorPath}
              viewerPoses={viewerPoses}
              structures={structures}
              detailTab={detailTab}
              setDetailTab={setDetailTab}
              selectedPoses={selectedPoses}
              selectedComparison={selectedComparison}
              selectedProfile={selectedProfile}
              admet={admet}
              posesLoading={posesLoading}
              shownModes={shownModes}
              setShownModes={setShownModes}
              poses={poses}
              compareNames={compareNames}
              setCompareNames={setCompareNames}
            />
          )}

          {page === 'analysis' && (
            <AnalysisPage
              runId={runId}
              variants={variants}
              variantsError={variantsError}
              variantsLoading={!variants && !variantsError}
            />
          )}
          {page === 'export' && <ConvertPanel runId={runId} />}

          {page === 'environment' && (
            <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto">
              <UpdatePanel />
              <Panel title="Environment" className="min-h-0 flex-1">
                <DoctorPanel />
              </Panel>
            </div>
          )}
        </main>
      </div>
    </div>
  )
}

/**
 * Overlay the best pose of several compounds.
 *
 * The viewer otherwise answers "how sure is the search about this
 * compound", by stacking one compound's modes. This answers the other
 * question a screen raises -- do these compounds occupy the same site, or
 * different ones -- which needs one pose each from several compounds.
 */
//: How tall the structure-and-contacts row is. "minimised" hides it, so
//: the ranked table gets the whole page while a library is being read
//: through; "tall" gives the figures most of it.
const VIEW_SIZES = {
  minimised: 'hidden',
  normal: 'min-h-[26rem] flex-[1.3]',
  tall: 'min-h-[44rem] flex-[3]',
}

const VIEW_SIZE_OPTIONS = [
  ['minimised', 'Minimised'],
  ['normal', 'Normal'],
  ['tall', 'Tall'],
]

function CompareBar({ ligands, compareNames, setCompareNames, selected, size, setSize }) {
  const [open, setOpen] = useState(false)
  const active = compareNames.length > 0

  const sizeControl = (
    <div className="ml-auto flex items-center gap-1">
      <span className="text-2xs text-ink-2">Structure view</span>
      {VIEW_SIZE_OPTIONS.map(([key, label]) => (
        <Button
          key={key}
          size="sm"
          variant={size === key ? 'primary' : 'ghost'}
          onClick={() => setSize(key)}
        >
          {label}
        </Button>
      ))}
    </div>
  )

  // With one compound there is nothing to compare, but the size control
  // still has to be reachable.
  if (ligands.length < 2) {
    return (
      <div className="flex shrink-0 items-center rounded-xl border border-line bg-surface-1 px-3 py-2">
        {sizeControl}
      </div>
    )
  }

  return (
    <div className="shrink-0 rounded-xl border border-line bg-surface-1 px-3 py-2">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-2xs font-semibold uppercase tracking-wider text-ink-2">
          Compare best poses
        </span>
        <Button size="sm" onClick={() => setOpen((v) => !v)}>
          {open ? 'Hide list' : `Choose compounds (${ligands.length})`}
        </Button>
        {active && (
          <>
            <span className="text-2xs text-ink-2">
              {compareNames.length} overlaid · the modes list is paused
            </span>
            <Button size="sm" variant="ghost" onClick={() => setCompareNames([])}>
              Back to modes
            </Button>
          </>
        )}
        {!active && (
          <span className="text-2xs text-ink-2">
            Showing the binding modes of {selected || 'the selected compound'}
          </span>
        )}
        {sizeControl}
      </div>

      {open && (
        <div className="mt-2 flex flex-wrap gap-1.5 border-t border-line pt-2">
          {ligands.map((l) => {
            const on = compareNames.includes(l.ligand)
            return (
              <button
                key={l.ligand}
                type="button"
                onClick={() =>
                  setCompareNames((current) =>
                    current.includes(l.ligand)
                      ? current.filter((n) => n !== l.ligand)
                      : [...current, l.ligand],
                  )
                }
                className={cx(
                  'rounded-lg border px-2 py-1 text-2xs transition',
                  on
                    ? 'border-accent bg-accent-wash font-semibold text-accent-strong'
                    : 'border-line text-ink-1 hover:bg-surface-2',
                )}
              >
                {l.ligand}
              </button>
            )
          })}
          <Button
            size="sm"
            variant="ghost"
            onClick={() => setCompareNames(ligands.map((l) => l.ligand))}
          >
            All
          </Button>
        </div>
      )}
    </div>
  )
}

/* ------------------------------------------------------------------ */

/**
 * A finished run's own log, read back from disk.
 *
 * The Progress page is where the pipeline reports every choice it made
 * without asking -- which chain it kept, which site it took, what it
 * discarded. Those are the lines you want weeks later when a number needs
 * explaining, and until now they were only visible while the job was
 * actually running.
 */
function StoredLog({ log, runId }) {
  if (!runId) {
    return (
      <Empty title="No run yet" icon="▸">
        Start a run to watch the pipeline work. Every automatic choice it
        makes is reported here as it happens.
      </Empty>
    )
  }
  if (!log) return <Spinner label="Reading the log" />
  if (!log.ok || !log.lines?.length) {
    return (
      <Empty title="This run left no log" icon="▸">
        Runs from before logging was added, or one whose log file was
        moved, show nothing here. The run's results are unaffected.
      </Empty>
    )
  }
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2">
      {log.truncated && (
        <Note tone="plain">
          Showing the end of the log. The whole file is in the run's
          logs/ folder.
        </Note>
      )}
      <pre className="min-h-0 flex-1 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-surface-2 p-3 font-mono text-2xs leading-relaxed text-ink-2">
        {log.lines.join('\n')}
      </pre>
    </div>
  )
}

/** One glyph per page. Drawn, not typed: an emoji renders differently on
 *  every platform and at icon size the differences are the whole signal. */
const GLYPHS = {
  setup: 'M3 4h10M3 8h7M3 12h4',
  run: 'M4 8l3 3 5-7',
  results: 'M3 13V7M8 13V3M13 13v-4',
  analysis: 'M4 3h6l3 3v7H4zM10 3v3h3',
  export: 'M8 11V3M5 6l3-3 3 3M3 13h10',
  environment: 'M8 3v3M8 10v3M3.5 8h3M9.5 8h3',
}

function Sidebar({ page, setPage, runId, running, collapsed, onToggle }) {
  // Pages that read a finished run are disabled until one is open, with the
  // reason given, rather than offered and then found empty.
  const needsRun = new Set(['results', 'analysis', 'export'])

  return (
    <nav
      className={cx(
        'rail flex shrink-0 flex-col overflow-hidden border-r border-line bg-surface-1 p-2',
        collapsed ? 'w-14' : 'w-56',
      )}
    >
      {PAGES.map(([key, label, hint, group]) => {
        const blocked = needsRun.has(key) && !runId
        const active = page === key
        return (
          <React.Fragment key={key}>
            {group && !collapsed && (
              <p className="mb-1 mt-3 px-3 text-2xs font-semibold uppercase tracking-wider text-ink-3">
                {group}
              </p>
            )}
            {group && collapsed && <div className="my-2 mx-2 border-t border-line" />}
            <button
              type="button"
              disabled={blocked}
              onClick={() => setPage(key)}
              title={blocked ? 'Open a run first' : collapsed ? label : hint}
              className={cx(
                'settle mb-0.5 flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-left',
                collapsed && 'justify-center px-0',
                active
                  ? 'bg-accent-wash'
                  : blocked
                    ? 'cursor-not-allowed opacity-45'
                    : 'hover:bg-surface-2',
              )}
            >
              <span className="relative shrink-0">
                <svg
                  viewBox="0 0 16 16"
                  aria-hidden="true"
                  className={cx(
                    'h-4 w-4',
                    active ? 'text-accent-strong' : 'text-ink-3',
                  )}
                >
                  <path
                    d={GLYPHS[key]}
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.5"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  />
                </svg>
                {key === 'run' && running && (
                  <span className="absolute -right-1 -top-1 h-1.5 w-1.5 animate-pulse rounded-full bg-accent" />
                )}
              </span>
              {!collapsed && (
                <span className="min-w-0 flex-1">
                  <span
                    className={cx(
                      'block truncate text-xs font-semibold',
                      active ? 'text-accent-strong' : 'text-ink-1',
                    )}
                  >
                    {label}
                  </span>
                  <span className="mt-0.5 block truncate text-2xs leading-snug text-ink-2">
                    {hint}
                  </span>
                </span>
              )}
            </button>
          </React.Fragment>
        )
      })}

      <div className="flex-1" />

      {!collapsed && <WorkspaceCard />}

      <button
        type="button"
        onClick={onToggle}
        title={collapsed ? 'Expand the sidebar' : 'Collapse the sidebar'}
        className={cx(
          'settle mt-1 flex items-center gap-2 rounded-lg px-3 py-2 text-ink-3 hover:bg-surface-2 hover:text-ink-1',
          collapsed && 'justify-center px-0',
        )}
      >
        <Chevron open={collapsed} className="h-3.5 w-3.5" />
        {!collapsed && <span className="text-2xs">Collapse</span>}
      </button>

      {!collapsed && (
        <p className="px-3 pb-1 text-2xs leading-snug text-ink-3">
          Created by Abdus Samad and Claude
        </p>
      )}
    </nav>
  )
}

/**
 * Where results are written, and a way to change it.
 *
 * Sits in the sidebar because it governs everything the app writes --
 * runs, converted files and exports all land under this folder -- rather
 * than belonging to any one page.
 */
function WorkspaceCard() {
  const [info, setInfo] = useState(null)
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    try {
      setInfo(await api.workspace())
    } catch {
      setInfo(null)
    }
  }, [])

  useEffect(() => {
    load()
  }, [load])

  async function apply(payload) {
    setBusy(true)
    setError('')
    try {
      const result = await api.setWorkspace(payload)
      if (!result.cancelled) {
        setEditing(false)
        await load()
        // Every page reads from the workspace, so the open run no longer
        // necessarily exists; a reload is honest about that.
        window.location.reload()
      }
    } catch (exc) {
      setError(exc.message)
    } finally {
      setBusy(false)
    }
  }

  if (!info) return null

  return (
    <div className="mt-2 rounded-lg border border-line bg-surface-2 p-2.5">
      <p className="text-2xs font-semibold uppercase tracking-wide text-ink-2">
        Results folder
      </p>
      {editing ? (
        <div className="mt-1.5 space-y-1.5">
          <Input
            value={draft}
            autoFocus
            spellCheck={false}
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && draft.trim()) apply({ path: draft.trim() })
              if (event.key === 'Escape') setEditing(false)
            }}
            placeholder="/path/to/folder"
            className="text-2xs"
          />
          <div className="flex gap-1">
            <Button
              size="sm"
              variant="primary"
              disabled={busy || !draft.trim()}
              onClick={() => apply({ path: draft.trim() })}
            >
              {busy ? 'Moving…' : 'Use this'}
            </Button>
            <Button size="sm" onClick={() => setEditing(false)} disabled={busy}>
              Cancel
            </Button>
          </div>
        </div>
      ) : (
        <>
          <p
            className="mt-1 break-all font-mono text-2xs leading-snug text-ink-1"
            title={info.path}
          >
            {info.path}
          </p>
          <p className="mt-1 text-2xs text-ink-3">
            {info.n_runs} run{info.n_runs === 1 ? '' : 's'} here
            {info.writable ? '' : ' · not writable'}
          </p>
          {info.pinned_by_env ? (
            <p className="mt-1 text-2xs text-ink-3">
              Set by VINAKIT_WORKSPACE; unset it to change this here.
            </p>
          ) : (
            <div className="mt-1.5 flex flex-wrap gap-1">
              {info.can_browse && (
                <Button size="sm" disabled={busy} onClick={() => apply({ browse: true })}>
                  {busy ? 'Waiting…' : 'Browse…'}
                </Button>
              )}
              <Button
                size="sm"
                disabled={busy}
                onClick={() => {
                  setDraft(info.path)
                  setEditing(true)
                }}
              >
                Type a path
              </Button>
            </div>
          )}
        </>
      )}
      {error && <p className="mt-1 text-2xs text-danger">{error}</p>}
    </div>
  )
}

function ResultsPage(props) {
  // Shut by default on a narrow window, where 224px of rail costs more
  // than the hunt it saves.
  const showRail = (props.results?.rows || []).length > 1
  const [railShut, setRailShut] = useState(
    () => typeof window !== 'undefined' && window.innerWidth < 1280,
  )
  const {
    runId, results, loading, error, selected, onSelect, admetByName,
    receptorPath, viewerPoses, structures, detailTab, setDetailTab,
    selectedPoses, selectedComparison, selectedProfile, admet,
    shownModes, setShownModes, poses, compareNames, setCompareNames,
    posesLoading,
  } = props

  // Properties opened at full width.
  //
  // They were a tab here once and were moved out to a page of their own,
  // for a good reason: twelve descriptors and seven rule panels do not
  // fit a 24 rem column. But the page cost more than it bought -- reading
  // a compound's logP meant navigating away from its pose and back, and
  // the page had to keep a second copy of the compound list to do it.
  //
  // So they come back as a tab and keep the room they need, the way the
  // 2D diagram already handles exactly this: a readable summary in the
  // column, and the full thing one click away.
  const [profileOpen, setProfileOpen] = useState(false)

  const [showSummary, setShowSummary] = useState(false)
  // How much of the page the structure and the 2D map get. The table and
  // the figures compete for one screen, and which one you want large
  // depends on whether you are picking a compound or looking at the one
  // you picked.
  const [viewSize, setViewSize] = useState('normal')
  // The 2D map already works out which residues the pose touches, so the
  // 3D view borrows them rather than asking the server a second time.
  const [contactResidues, setContactResidues] = useState([])
  // The measured atom pairs behind those contacts, drawn in 3D as dashed
  // lines the way a PyMOL distance object is.
  const [contactLines, setContactLines] = useState([])

  // The compounds the 2D panel offers, in the order the table ranks them,
  // under the display names the table shows. Picking one there sets the
  // same selection the table does, so the table row, the 3D view, the
  // modes list and the Properties page all move together -- one answer to
  // "which compound am I looking at" rather than one per panel.
  const rankedNames = useMemo(
    () => (results?.rows || []).map((row) => row.ligand),
    [results],
  )

  // What the 3D view is doing, for the 2D panel to compare itself against.
  const compare = useMemo(() => {
    if (!compareNames.length) return null
    const key = normalise(selected || '')
    return {
      count: compareNames.length,
      includesSelected: compareNames.some((name) => normalise(name) === key),
    }
  }, [compareNames, selected])

  if (loading) return <Spinner label="Opening run" />
  if (error) return <Note tone="bad">{error}</Note>
  if (!runId || !results) {
    return (
      <Empty title="No run open" icon="▤">
        Finish a run, or open an earlier one from the menu at the top right.
      </Empty>
    )
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-4">
      <CompareBar
        ligands={poses?.ligands || []}
        compareNames={compareNames}
        setCompareNames={setCompareNames}
        selected={selected}
        size={viewSize}
        setSize={setViewSize}
      />

      {/* Hidden rather than unmounted: taking the viewer out of the tree
          would drop the WebGL context, and coming back would re-download
          and re-parse the receptor and lose the camera. */}
      <div
        className={cx(
          'grid grid-cols-1 gap-4',
          showRail
            ? 'lg:grid-cols-[minmax(0,1fr)_auto_24rem]'
            : 'lg:grid-cols-[minmax(0,1fr)_24rem]',
          VIEW_SIZES[viewSize] || VIEW_SIZES.normal,
        )}
      >
        {posesLoading && !viewerPoses.length ? (
          <div className="flex min-h-[20rem] items-center justify-center rounded-xl border border-line bg-surface-1">
            <Spinner label="Reading the poses" />
          </div>
        ) : (
          <Viewer3D
            receptorPath={receptorPath}
            poses={viewerPoses}
            crystalPath={structures?.crystal_ligand?.path}
            box={structures?.box}
            highlightResidues={contactResidues}
            interactionLines={contactLines}
          />
        )}

        {showRail && (
          <CompoundRail
            rows={results.rows}
            selected={selected}
            onSelect={onSelect}
            collapsed={railShut}
            onToggleCollapse={() => setRailShut((v) => !v)}
          />
        )}

        <div className="flex min-h-0 flex-col gap-2">
          <nav className="flex gap-1 rounded-xl border border-line bg-surface-1 p-1">
            {DETAIL_TABS.map(([key, label]) => (
              <button
                key={key}
                type="button"
                onClick={() => setDetailTab(key)}
                className={cx(
                  'flex-1 rounded-lg px-2 py-1.5 text-2xs font-medium transition',
                  detailTab === key
                    ? 'bg-accent-wash text-accent-strong'
                    : 'text-ink-2 hover:bg-surface-2 hover:text-ink-1',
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
            {/* While the pose analysis is still being read, say that.
                PosePanel's own empty state asks you to pick a row, which
                is wrong advice when a row is already picked and the data
                behind it simply has not arrived. */}
            {detailTab === 'poses' && posesLoading && !selectedPoses && (
              <div className="flex h-full items-center justify-center">
                <Spinner label="Reading the poses" />
              </div>
            )}
            {detailTab === 'poses' && !(posesLoading && !selectedPoses) && (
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
                onSetModes={setShownModes}
              />
            )}
            {detailTab === 'properties' && (
              <ProfileTab
                profile={selectedProfile}
                caveats={admet?.caveats}
                loaded={Boolean(admet)}
                onEnlarge={() => setProfileOpen(true)}
              />
            )}
            {detailTab === 'diagram' && (
              <Diagram2D
                runId={runId}
                ligand={selectedPoses?.ligand || selected}
                ligandLabel={selected}
                ligands={rankedNames}
                onSelectLigand={onSelect}
                modes={selectedPoses?.modes || []}
                compare={compare}
                onResidues={setContactResidues}
                onLines={setContactLines}
              />
            )}
          </Panel>
        </div>
      </div>

      <Panel
        collapsible
        badge={results.rows?.length ?? 0}
        title="Ranked compounds"
        subtitle={`${results.rows?.length ?? 0} docked states · ${runId}`}
        actions={
          <Button size="sm" onClick={() => setShowSummary((v) => !v)}>
            {showSummary ? 'Hide report' : 'Show report'}
          </Button>
        }
        /* Sized by its contents, not by what the viewer left over.
           `flex-1` made this a 16rem box sharing the leftover height, so
           a two-row table got a 115px scroller for 127px of rows and
           neither row was fully visible -- the page below had room and
           main already scrolls. It still caps, so a 500-compound screen
           scrolls its table instead of burying everything under it. */
        className={cx(
          'shrink-0',
          viewSize === 'minimised' ? 'min-h-[24rem]' : 'min-h-[16rem]',
          'max-h-[75vh]',
        )}
      >
        {showSummary ? (
          <pre className="whitespace-pre-wrap break-words font-mono text-2xs leading-relaxed text-ink-2">
            {results.summary || 'No summary was written for this run.'}
          </pre>
        ) : (
          <>
            <RunCaveats caveats={results.caveats} />
            <ResultsTable
              rows={results.rows}
              columns={results.columns}
              selected={selected}
              onSelect={onSelect}
              admetByName={admetByName}
            />
          </>
        )}
      </Panel>

      {/* Saving the score table is a routine end to reading it, so it sits
          with the table rather than on the conversion page, where it was
          filed next to turning 63 pose files into mol2. */}
      <ContactsExport runId={runId} />

      {profileOpen && (
        <Lightbox
          title={selected || 'Compound properties'}
          subtitle="Computed from structure; none of it is measured"
          onClose={() => setProfileOpen(false)}
        >
          <div className="mx-auto max-w-4xl">
            <AdmetPanel profile={selectedProfile} caveats={admet?.caveats} />
          </div>
        </Lightbox>
      )}
    </div>
  )
}

/**
 * The selected compound's descriptors, in the detail column.
 *
 * Narrow on purpose: the cards that sit two-up on a full page stack here,
 * and anything that wants the room opens at full width instead of being
 * squeezed.
 */
function ProfileTab({ profile, caveats, loaded, onEnlarge }) {
  if (!loaded) return <Spinner label="Profiling compounds" />
  if (!profile) {
    return (
      <Empty title="No profile for this compound" icon="◎">
        Profiling needs the SMILES that were docked, not just the poses
        that came out.
      </Empty>
    )
  }
  return (
    <div className="flex h-full min-h-0 flex-col gap-2">
      <div className="flex justify-end">
        <Button size="sm" variant="ghost" onClick={onEnlarge}>
          Enlarge ⤢
        </Button>
      </div>
      <div className="min-h-0 flex-1 overflow-auto">
        <AdmetPanel profile={profile} caveats={caveats} compact />
      </div>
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

function Header({ runs, runId, onOpenRun, job, theme, onToggleTheme, onOpenPalette }) {
  const [open, setOpen] = useState(false)
  return (
    <header className="flex shrink-0 items-center justify-between gap-4 border-b border-line bg-surface-1 px-4 py-2.5">
      <div className="flex items-baseline gap-3">
        <h1 className="font-mono text-sm font-semibold tracking-tight text-ink-1">
          vinakit
        </h1>
        <span className="text-2xs text-ink-2">AutoDock Vina workflow</span>
      </div>

      <div className="flex items-center gap-3">
        <button
          type="button"
          onClick={onOpenPalette}
          title="Search runs, compounds and pages"
          className="settle group flex items-center gap-2 rounded-lg border border-line bg-surface-2 px-2.5 py-1.5 text-ink-3 hover:border-line-strong hover:text-ink-2"
        >
          <svg viewBox="0 0 16 16" aria-hidden="true" className="h-3.5 w-3.5">
            <circle cx="7" cy="7" r="4.5" fill="none" stroke="currentColor" strokeWidth="1.5" />
            <path d="M10.5 10.5L14 14" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
          </svg>
          <span className="hidden text-2xs sm:block">Search</span>
          <kbd className="hidden rounded border border-line bg-surface-1 px-1 font-mono text-[10px] sm:block">
            /
          </kbd>
        </button>
        {job && (
          <span className="flex items-center gap-1.5 text-2xs text-ink-2">
            <span
              className={cx(
                'h-1.5 w-1.5 rounded-full',
                job.status === 'running'
                  ? 'animate-pulse bg-accent'
                  : job.status === 'succeeded'
                    ? 'bg-good'
                    : job.status === 'failed'
                      ? 'bg-bad'
                      : 'bg-ink-3',
              )}
            />
            {job.label} · {job.status}
          </span>
        )}

        <Button
          size="sm"
          variant="ghost"
          onClick={onToggleTheme}
          title={theme === 'dark' ? 'Switch to light' : 'Switch to dark'}
          aria-label={theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}
        >
          {theme === 'dark' ? '☀ Light' : '☽ Dark'}
        </Button>

        <div className="relative">
          <Button onClick={() => setOpen((v) => !v)}>
            {runId ? <span className="font-mono">{runId}</span> : 'Open a run'} ▾
          </Button>
          {open && (
            <div className="absolute right-0 z-50 mt-1 max-h-80 w-80 overflow-auto rounded-xl border border-line bg-surface-1 p-1 shadow-xl">
              {runs.length === 0 && (
                <p className="px-3 py-3 text-xs text-ink-2">No runs yet.</p>
              )}
              {runs.map((run) => (
                <button
                  key={run.id}
                  type="button"
                  onClick={() => {
                    setOpen(false)
                    onOpenRun(run.id)
                  }}
                  className="flex w-full items-center justify-between gap-2 rounded-lg px-3 py-2 text-left hover:bg-surface-2"
                >
                  <span className="truncate font-mono text-2xs text-ink-1">
                    {run.id}
                  </span>
                  {run.has_results ? (
                    <Verdict value="pass">results</Verdict>
                  ) : (
                    <span className="text-2xs text-ink-3">incomplete</span>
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

/**
 * What qualifies this table, stated above it.
 *
 * These are the run's own validation checks, which were written into
 * summary.txt and shown only behind "Show report". That is the wrong place
 * for them: the single most important fact about a blind run -- that its
 * scores are not comparable between ligands -- was one click away from the
 * ranking it invalidates, and nothing on the table hinted it was there.
 *
 * The first two are shown; the rest open on request. A wall of warnings
 * above every table teaches people to scroll past all of them, which
 * costs more than it saves.
 */
function RunCaveats({ caveats }) {
  const [open, setOpen] = useState(false)

  // The table works out the score-resolution warning itself, from the rows
  // it is drawing, and words it better. Repeating it here would put the
  // same finding on screen twice.
  const relevant = (caveats || []).filter((c) => c.code !== 'ranking-resolution')
  if (!relevant.length) return null

  // A failure is never folded away. The whole reason these moved out of
  // "Show report" was that the one fact which invalidates a ranking was a
  // click from the ranking; hiding it behind a different click would put
  // it back. Warnings do fold: they are worth reading once, not worth a
  // wall above every table forever.
  const failures = relevant.filter((c) => c.level === 'fail')
  const warnings = relevant.filter((c) => c.level !== 'fail')

  const body = (caveat) => (
    <div
      key={caveat.code + caveat.message}
      className={cx(
        'rounded-lg border px-3 py-2',
        caveat.level === 'fail'
          ? 'border-bad/40 bg-bad-wash'
          : 'border-warn/40 bg-warn-wash',
      )}
    >
      <p className="text-xs leading-relaxed text-ink-1">{caveat.message}</p>
      {caveat.detail && (
        <p className="mt-0.5 text-2xs leading-relaxed text-ink-2">{caveat.detail}</p>
      )}
    </div>
  )

  return (
    <div className="mb-3 space-y-1.5">
      {failures.map(body)}

      {warnings.length > 0 && (
        <div className="overflow-hidden rounded-lg border border-warn/40 bg-warn-wash">
          <button
            type="button"
            onClick={() => setOpen((v) => !v)}
            aria-expanded={open}
            className="settle flex w-full items-center gap-2 px-3 py-2 text-left hover:bg-warn/10"
          >
            <Chevron open={open} className="text-warn" />
            <span className="min-w-0 flex-1 truncate text-xs font-medium text-ink-1">
              {open
                ? `${warnings.length} check${warnings.length === 1 ? '' : 's'} from this run`
                : warnings[0].message}
            </span>
            {!open && warnings.length > 1 && (
              <span className="shrink-0 rounded-full bg-warn/20 px-2 py-0.5 text-[11px] text-ink-1 tnum">
                +{warnings.length - 1}
              </span>
            )}
          </button>
          <Disclosure open={open}>
            <div className="space-y-1.5 border-t border-warn/30 px-3 py-2">
              {warnings.map((caveat) => (
                <div key={caveat.code + caveat.message}>
                  <p className="text-xs leading-relaxed text-ink-1">
                    {caveat.message}
                  </p>
                  {caveat.detail && (
                    <p className="mt-0.5 text-2xs leading-relaxed text-ink-2">
                      {caveat.detail}
                    </p>
                  )}
                </div>
              ))}
            </div>
          </Disclosure>
        </div>
      )}
    </div>
  )
}
