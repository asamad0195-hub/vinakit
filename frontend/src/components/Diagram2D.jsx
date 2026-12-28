import React, { useEffect, useRef, useState } from 'react'
import { api } from '../api.js'
import { Button, Empty, Lightbox, Note, Select, Spinner, cx } from './ui.jsx'
import { saveText } from '../save.js'

/**
 * The schematic 2D interaction diagram.
 *
 * Two things about how it is shown matter as much as what it draws.
 *
 * The diagram is laid out at a fixed pixel size, with a ring of residue
 * chips around the molecule. Squeezing that into a 384 px side column, as
 * this used to be, overlaps every chip with its neighbours: the figure is
 * not responsive, it is a drawing. So the side column gets a readable
 * thumbnail and the diagram proper opens at full size.
 *
 * The caption the server returns travels with the figure rather than being
 * dropped: it states that the layout carries no geometric meaning, and, if
 * the receptor was read without chemical perception, that whole classes of
 * interaction are missing from the picture rather than absent from the
 * pose. A clean-looking diagram with no caption would imply a complete one.
 *
 * The panel also names its own subject. It used to take the compound from
 * the table's selected row and the pose from the 3D view's tick list, and
 * say neither, so the figure could change from an action on another tab
 * and -- in compare mode, where the 3D view overlays several compounds --
 * the two views would show different molecules side by side with nothing
 * to say so. A figure that does not state what it is of is one that gets
 * captioned with the wrong name.
 */
export default function Diagram2D({
  runId,
  ligand,
  ligandLabel,
  ligands = [],
  onSelectLigand,
  modes = [],
  compare = null,
  onResidues,
  onLines,
}) {
  const [state, setState] = useState({ status: 'idle' })
  const [theme, setTheme] = useState('dark')
  // Which pose is drawn, chosen here rather than inherited.
  //
  // This used to be whichever mode happened to sit first in the 3D
  // view's tick list, on the other tab. Ticking a box over there
  // silently redrew this figure, and picking any mode but the ranked one
  // left the panel reading "No diagram for this pose" with nothing to say
  // what had done it. The two views draw different numbers of poses --
  // 3D overlays as many as you tick, this draws exactly one -- so they
  // get a control each instead of one pretending to serve both.
  const [pose, setPose] = useState(1)
  // How residues are chosen: the interactions ProLIF typed, or everything
  // within a distance of the pose. These answer different questions, so
  // the control says which is which rather than calling both "contacts".
  const [cutoff, setCutoff] = useState(0)
  // Which interaction types to draw. null means every type the pose has,
  // under the standing rule that van der Waals contacts are left out as
  // noise; a list means exactly those types and nothing else.
  const [kinds, setKinds] = useState(null)
  const [showKinds, setShowKinds] = useState(false)
  const [expanded, setExpanded] = useState(false)
  const [saved, setSaved] = useState('')

  // Modes this compound has, and which of them analysis actually ran on.
  // The server marks them; a picker built from the mode list alone would
  // offer every mode and answer 404 for all but the ranked one.
  const modeList = Array.isArray(modes) ? modes : []
  const modesKey = modeList
    .map((m) => `${m.mode}:${m.has_interactions ? 1 : 0}`)
    .join(',')
  const firstDrawable = modeList.find((m) => m.has_interactions)

  // A different compound is a different question, and its pose may not make
  // any of the types that were picked for the last one -- a filter carried
  // across would show an empty diagram that looks like a finding. The pose
  // goes back to the best one analysis covers for the same reason: mode 4
  // of the last compound says nothing about this one.
  useEffect(() => {
    setKinds(null)
    setShowKinds(false)
    setPose(firstDrawable ? firstDrawable.mode : 1)
    // firstDrawable is derived from modesKey, which is in the list.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ligand, runId, modesKey])

  const kindsKey = kinds ? kinds.join(',') : ''

  useEffect(() => {
    if (!runId || !ligand) {
      setState({ status: 'idle' })
      return undefined
    }
    let cancelled = false
    setState({ status: 'loading' })
    api
      .diagram(runId, ligand, pose, false, {
        theme,
        // Drawn generously and scaled down to fit, rather than drawn small:
        // the chips keep their spacing relative to the molecule either way,
        // and the same file is what gets exported.
        width: expanded ? 1100 : 680,
        height: expanded ? 820 : 500,
        cutoff,
        kinds,
      })
      .then((data) => {
        if (cancelled) return
        setState({ status: 'ready', data })
        // The 3D view highlights the same residues, so hand them up rather
        // than have it ask the server for the contacts all over again.
        if (onResidues) onResidues(data.residues || [])
        // The 3D view draws a dashed line for each of these, so both views
        // show the same contacts under the same filter.
        if (onLines) onLines(data.lines || [])
      })
      .catch((error) => !cancelled && setState({ status: 'error', error: error.message }))
    return () => {
      cancelled = true
    }
    // onResidues is left out on purpose: a parent that passes a fresh
    // arrow function each render would otherwise refetch the diagram on
    // every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runId, ligand, pose, theme, expanded, cutoff, kindsKey])

  // The pickers are rendered in every state, not only when a figure came
  // back. They used to sit below an early return, so a pose that failed to
  // draw replaced the controls with its own error -- including the control
  // you would have used to pick a different pose.
  const ready = state.status === 'ready'
  const data = ready ? state.data : null

  const picker = (
    <div className="flex flex-wrap items-center gap-1.5">
      {ligands.length > 1 && (
        <Select
          value={ligandLabel || ''}
          onChange={(event) => onSelectLigand && onSelectLigand(event.target.value)}
          className="w-auto min-w-0 flex-1"
          title="Which compound is drawn"
        >
          {ligands.map((name) => (
            <option key={name} value={name}>
              {name}
            </option>
          ))}
        </Select>
      )}
      {modeList.length > 1 && (
        <Select
          value={pose}
          onChange={(event) => setPose(Number(event.target.value))}
          className="w-auto"
          title="Which binding mode is drawn"
        >
          {modeList.map((mode) => (
            <option
              key={mode.mode}
              value={mode.mode}
              disabled={!mode.has_interactions}
            >
              {`Pose ${mode.mode}`}
              {typeof mode.affinity === 'number'
                ? ` · ${mode.affinity.toFixed(2)}`
                : ''}
              {mode.has_interactions ? '' : ' · not analysed'}
            </option>
          ))}
        </Select>
      )}
    </div>
  )

  // Compare mode overlays several compounds' best poses in 3D while this
  // panel can only draw one. Saying nothing left the two views showing
  // different compounds side by side, each labelled only in its own
  // corner, which is how a figure ends up captioned with the wrong name.
  const mismatch = compare && compare.count > 0 && (
    <Note tone="warn">
      The 3D view is overlaying the best poses of {compare.count} compound
      {compare.count === 1 ? '' : 's'}.{' '}
      {compare.includesSelected
        ? `This diagram is of ${ligandLabel} alone.`
        : `${ligandLabel} is not one of them, so the two views are showing different compounds.`}
    </Note>
  )

  if (!ready) {
    return (
      <div className="flex h-full min-h-0 flex-col gap-2">
        {picker}
        {mismatch}
        {state.status === 'loading' ? (
          <div className="flex flex-1 items-center justify-center">
            <Spinner label="Drawing interactions" />
          </div>
        ) : state.status === 'error' ? (
          <Empty title="No diagram for this pose" icon="◇">
            {state.error}
          </Empty>
        ) : (
          <Empty title="No pose selected" icon="◇">
            Choose a compound to see its contacts drawn in 2D.
          </Empty>
        )}
      </div>
    )
  }

  async function download() {
    const name = `${ligand}-pose${pose}-interactions-${theme}.svg`
    try {
      const result = await saveText(data.svg, name, 'image/svg+xml')
      setSaved(result.cancelled ? '' : result.path || name)
    } catch (exc) {
      setSaved('')
      console.error(exc)
    }
  }

  // The SVG carries its own width and height. Letting it fill the width of
  // whatever box it is in, with the aspect ratio preserved, is what keeps
  // the chips legible instead of overlapping.
  const figure = (
    <div
      data-testid="interaction-diagram"
      className="[&>svg]:h-auto [&>svg]:w-full"
      dangerouslySetInnerHTML={{ __html: data.svg }}
    />
  )

  const nearCount = Object.keys(data.nearest || {}).length
  const available = data.available || {}
  const availableKinds = Object.keys(available).sort(
    (a, b) => available[b] - available[a] || a.localeCompare(b),
  )
  const filtered = Array.isArray(kinds)

  return (
    <div className="flex h-full min-h-0 flex-col gap-2">
      {picker}
      {mismatch}
      <div className="flex flex-wrap items-center gap-1.5">
        <KindFilter
          available={availableKinds}
          counts={available}
          labels={data.labels || {}}
          colours={data.colours || {}}
          chosen={kinds}
          setChosen={setKinds}
          open={showKinds}
          setOpen={setShowKinds}
        />
        <Select
          value={cutoff}
          onChange={(event) => setCutoff(Number(event.target.value))}
          className="w-auto"
          title="Which residues to draw"
        >
          <option value={0}>Detected interactions only</option>
          <option value={3.5}>Within 3.5 Å</option>
          <option value={4}>Within 4.0 Å</option>
          <option value={4.5}>Within 4.5 Å</option>
          <option value={5}>Within 5.0 Å</option>
          <option value={6}>Within 6.0 Å</option>
        </Select>
        <Select
          value={theme}
          onChange={(event) => setTheme(event.target.value)}
          className="w-auto"
        >
          <option value="dark">Dark</option>
          <option value="paper">White — for print</option>
        </Select>
        <Button size="sm" variant="ghost" onClick={() => setExpanded(true)}>
          Enlarge ⤢
        </Button>
        <Button size="sm" onClick={download}>
          Save SVG
        </Button>
      </div>

      {saved && <Note tone="good">Saved to {saved}</Note>}

      {cutoff > 0 && (
        <p className="text-2xs leading-snug text-ink-2">
          {nearCount} residue{nearCount === 1 ? '' : 's'} within {cutoff} A of
          the pose. Those with no line to the ligand are near it but had no
          interaction detected.
        </p>
      )}

      {filtered && (
        <Note tone="warn">
          Showing {kinds.length} of {availableKinds.length} interaction type
          {availableKinds.length === 1 ? '' : 's'}. Residues contacting the
          ligand by any other type are hidden, not absent.
        </Note>
      )}

      {data.ok ? (
        <button
          type="button"
          onClick={() => setExpanded(true)}
          title="Click to open at full size"
          // A floor and a ceiling, not flex-1: in the narrow side column a
          // flexible box collapsed to a few pixels and the diagram showed
          // as a sliver.
          className="max-h-[22rem] min-h-[11rem] shrink-0 cursor-zoom-in overflow-hidden rounded-xl border border-line bg-surface-2 p-2 text-left"
        >
          {figure}
        </button>
      ) : (
        <Empty title="Could not draw this pose">{data.error}</Empty>
      )}

      {data.caption && <Note tone="info">{data.caption}</Note>}

      {expanded && (
        <Lightbox
          title={`${ligand} — pose ${pose}`}
          subtitle="Contacts from the top-scoring pose. The layout is schematic: distances on this drawing mean nothing."
          onClose={() => setExpanded(false)}
          actions={
            <Button size="sm" onClick={download}>
              Save SVG
            </Button>
          }
        >
          <div className="mx-auto max-w-5xl">
            {figure}
            {data.caption && (
              <p className="mt-3 text-xs leading-relaxed text-ink-2">{data.caption}</p>
            )}
          </div>
        </Lightbox>
      )}
    </div>
  )
}

/**
 * Pick which interaction types the diagram draws.
 *
 * Only the types this pose actually makes are offered: a checkbox for a
 * type with nothing behind it invites the reading that the search failed
 * rather than that the pose does not make it. Each row carries the colour
 * the diagram draws that type in, so the control and the figure can be
 * read against each other without a legend lookup.
 */
function KindFilter({ available, counts, labels, colours, chosen, setChosen, open, setOpen }) {
  const boxRef = useRef(null)

  useEffect(() => {
    if (!open) return undefined
    function onDown(event) {
      if (boxRef.current && !boxRef.current.contains(event.target)) setOpen(false)
    }
    function onKey(event) {
      if (event.key === 'Escape') setOpen(false)
    }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDown)
      document.removeEventListener('keydown', onKey)
    }
  }, [open, setOpen])

  if (!available.length) return null

  // What "no filter" actually draws: every type except van der Waals, which
  // is held back as noise. The ticks have to match the figure, so the
  // default state shows vdW unticked rather than showing it ticked and
  // then not drawing it.
  const fallback = available.filter((kind) => kind !== 'vdwcontact')
  const active = Array.isArray(chosen) ? chosen : fallback
  const filtered = Array.isArray(chosen)

  function same(a, b) {
    return a.length === b.length && a.every((kind) => b.includes(kind))
  }

  function toggle(kind) {
    const next = active.includes(kind)
      ? active.filter((k) => k !== kind)
      : [...active, kind]
    // Nothing ticked would be a blank figure, and the request carries no
    // way to say "draw none" -- an empty list reads as "no filter" at the
    // other end, so the diagram would quietly come back full.
    if (!next.length) return
    // Back at the default means no filter, so the caption stops claiming a
    // restriction the figure does not have.
    setChosen(same(next, fallback) ? null : next)
  }

  return (
    <div className="relative" ref={boxRef}>
      <Button
        size="sm"
        variant={filtered ? 'primary' : 'ghost'}
        onClick={() => setOpen(!open)}
        title="Choose which interaction types are drawn"
      >
        Interactions {filtered ? `${active.length}/${available.length}` : '· all'} ▾
      </Button>

      {open && (
        <div className="absolute left-0 top-full z-30 mt-1 w-64 rounded-xl border border-line bg-surface-1 p-2 shadow-2xl">
          <div className="mb-1.5 flex items-center justify-between gap-2 border-b border-line pb-1.5">
            <span className="text-2xs font-semibold uppercase tracking-wider text-ink-2">
              Types in this pose
            </span>
            <Button size="sm" variant="ghost" onClick={() => setChosen(null)}>
              Reset
            </Button>
          </div>
          <div className="max-h-64 space-y-0.5 overflow-auto">
            {available.map((kind) => {
              const on = active.includes(kind)
              return (
                <button
                  key={kind}
                  type="button"
                  onClick={() => toggle(kind)}
                  className={cx(
                    'flex w-full items-center gap-2 rounded-lg px-2 py-1 text-left text-2xs transition',
                    on ? 'bg-surface-2 text-ink-1' : 'text-ink-2 hover:bg-surface-2',
                  )}
                >
                  <span
                    className={cx(
                      'flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded border text-[9px] leading-none',
                      on ? 'border-transparent text-white' : 'border-line text-transparent',
                    )}
                    style={{ background: on ? colours[kind] || '#64748b' : 'transparent' }}
                  >
                    ✓
                  </span>
                  <span className="min-w-0 flex-1 truncate">{labels[kind] || kind}</span>
                  <span className="shrink-0 font-mono text-ink-2">{counts[kind]}</span>
                </button>
              )
            })}
          </div>
          <p className="mt-1.5 border-t border-line pt-1.5 text-2xs leading-snug text-ink-2">
            van der Waals contacts are off unless ticked: almost every residue
            lining a pocket makes one.
          </p>
        </div>
      )}
    </div>
  )
}
