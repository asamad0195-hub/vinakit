import React, { useEffect, useState } from 'react'
import { api } from '../api.js'
import { Button, Empty, Lightbox, Note, Select, Spinner } from './ui.jsx'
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
 */
export default function Diagram2D({ runId, ligand, pose = 1, onResidues }) {
  const [state, setState] = useState({ status: 'idle' })
  const [includeVdw, setIncludeVdw] = useState(false)
  const [theme, setTheme] = useState('dark')
  // How residues are chosen: the interactions ProLIF typed, or everything
  // within a distance of the pose. These answer different questions, so
  // the control says which is which rather than calling both "contacts".
  const [cutoff, setCutoff] = useState(0)
  const [expanded, setExpanded] = useState(false)
  const [saved, setSaved] = useState('')

  useEffect(() => {
    if (!runId || !ligand) {
      setState({ status: 'idle' })
      return undefined
    }
    let cancelled = false
    setState({ status: 'loading' })
    api
      .diagram(runId, ligand, pose, includeVdw, {
        theme,
        // Drawn generously and scaled down to fit, rather than drawn small:
        // the chips keep their spacing relative to the molecule either way,
        // and the same file is what gets exported.
        width: expanded ? 1100 : 680,
        height: expanded ? 820 : 500,
        cutoff,
      })
      .then((data) => {
        if (cancelled) return
        setState({ status: 'ready', data })
        // The 3D view highlights the same residues, so hand them up rather
        // than have it ask the server for the contacts all over again.
        if (onResidues) onResidues(data.residues || [])
      })
      .catch((error) => !cancelled && setState({ status: 'error', error: error.message }))
    return () => {
      cancelled = true
    }
    // onResidues is left out on purpose: a parent that passes a fresh
    // arrow function each render would otherwise refetch the diagram on
    // every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runId, ligand, pose, includeVdw, theme, expanded, cutoff])

  if (state.status === 'idle') {
    return (
      <Empty title="No pose selected" icon="◇">
        Choose a compound to see its contacts drawn in 2D.
      </Empty>
    )
  }
  if (state.status === 'loading') {
    return (
      <div className="flex h-full items-center justify-center">
        <Spinner label="Drawing interactions" />
      </div>
    )
  }
  if (state.status === 'error') {
    return (
      <Empty title="No diagram for this pose" icon="◇">
        {state.error}
      </Empty>
    )
  }

  const { data } = state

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
      className="[&>svg]:h-auto [&>svg]:w-full"
      dangerouslySetInnerHTML={{ __html: data.svg }}
    />
  )

  const nearCount = Object.keys(data.nearest || {}).length

  return (
    <div className="flex h-full min-h-0 flex-col gap-2">
      <div className="flex flex-wrap items-center gap-1.5">
        <Button
          size="sm"
          variant={includeVdw ? 'primary' : 'ghost'}
          onClick={() => setIncludeVdw((v) => !v)}
        >
          van der Waals
        </Button>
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
          Full size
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
