import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { api } from '../api'
import VariantPanel from './VariantPanel.jsx'
import { Button, Checkbox, Empty, Field, Lightbox, Note, Panel, Select, Spinner, cx } from './ui'
import { reveal, saveServerFile } from '../save.js'
import { bestPoseScene } from '../pocketScene.js'
import { DEFAULT_STYLE, renderToPng } from '../viewerScene.js'

// Figures are rendered by Matplotlib on the Python side rather than drawn in
// the browser, because what a journal asks for is a vector file at a stated
// size with selectable text -- which a screenshot of a web chart is not.

const FORMAT_NOTES = {
  svg: 'Vector. Editable in Illustrator or Inkscape. The usual first choice.',
  pdf: 'Vector, fonts embedded as TrueType. Best for LaTeX.',
  png: 'Raster at the chosen resolution. For slides and previews.',
  tiff: 'Raster. Some journals require TIFF at 300 or 600 dpi.',
  eps: 'Vector, for older submission systems that still insist on it.',
}

const DPI_CHOICES = [
  [150, '150 - screen'],
  [300, '300 - journal minimum'],
  [600, '600 - line art'],
]

// Printed column widths. Drawing a figure at the width it will appear
// means nothing is rescaled afterwards, which is what keeps type sizes and
// line weights to the spec rather than near it.
const WIDTH_CHOICES = [
  ['single', 'Single column — 89 mm'],
  ['intermediate', 'Intermediate — 120 mm'],
  ['double', 'Double column — 183 mm'],
]

// The run already knows every value a methods section needs -- which Vina
// build, which pH, how the box was placed -- so writing one by hand is an
// hour spent recovering information the tool never lost. Versions come from
// the run's own log rather than this machine, so describing an old run after
// an upgrade still reports what actually produced the results.
function MethodsPanel({ runId }) {
  const [report, setReport] = useState(null)
  const [error, setError] = useState('')
  const [caveat, setCaveat] = useState(true)
  const [copied, setCopied] = useState(false)

  useEffect(() => {
    let live = true
    setReport(null)
    setError('')
    api
      .methods(runId, caveat)
      .then((data) => live && setReport(data))
      .catch((exc) => live && setError(exc.message))
    return () => {
      live = false
    }
  }, [runId, caveat])

  async function copy() {
    if (!report) return
    await navigator.clipboard.writeText(report.text)
    setCopied(true)
    setTimeout(() => setCopied(false), 1800)
  }

  function download() {
    if (!report) return
    const blob = new Blob([report.text], { type: 'text/markdown' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `${runId}_methods.md`
    document.body.appendChild(link)
    link.click()
    link.remove()
    URL.revokeObjectURL(url)
  }

  if (error) {
    return (
      <Panel title="Methods" subtitle="Generated from what this run recorded">
        <p className="text-xs text-rose-600">{error}</p>
      </Panel>
    )
  }
  if (!report) {
    return (
      <Panel title="Methods" subtitle="Generated from what this run recorded">
        <Spinner label="Reading the run…" />
      </Panel>
    )
  }

  return (
    <Panel
      title="Methods"
      subtitle={`${report.references.length} reference${
        report.references.length === 1 ? '' : 's'
      }, from this run's own record`}
    >
      <div className="flex flex-wrap items-center gap-2">
        <Button onClick={copy}>{copied ? 'Copied' : 'Copy text'}</Button>
        <Button variant="ghost" onClick={download}>
          Download .md
        </Button>
        <Checkbox
          checked={caveat}
          onChange={() => setCaveat((on) => !on)}
          label="Include the scoring caveat"
        />
      </div>

      <div className="mt-3 max-h-64 overflow-auto rounded-xl border border-line bg-surface-2 p-3">
        {report.paragraphs.map((paragraph) => (
          <p
            key={paragraph.slice(0, 40)}
            className="mb-2 text-xs leading-relaxed text-ink-1"
          >
            {paragraph}
          </p>
        ))}
        {caveat && (
          <p className="mb-2 text-xs leading-relaxed text-ink-2">
            {report.caveat}
          </p>
        )}
      </div>

      <div className="mt-3 max-h-40 overflow-auto rounded-xl border border-line bg-surface-2 p-3">
        <p className="mb-2 text-2xs font-semibold uppercase tracking-wide text-ink-2">
          References
        </p>
        <ol className="list-decimal space-y-1 pl-4">
          {report.references.map((reference) => (
            <li key={reference.key} className="text-2xs leading-relaxed text-ink-2">
              {reference.text}
              {reference.annual && (
                <span className="ml-1 text-amber-700">
                  — check for a newer database issue
                </span>
              )}
            </li>
          ))}
        </ol>
      </div>

      <Note className="mt-2">{report.verify_note}</Note>

      {report.gaps.length > 0 && (
        <div className="mt-2 rounded-xl border border-amber-300 bg-amber-50 p-3">
          <p className="text-2xs font-semibold uppercase tracking-wide text-amber-900">
            Not recorded by this run — fill these in yourself
          </p>
          {report.gaps.map((gap) => (
            <p key={gap} className="mt-1 text-2xs leading-relaxed text-amber-900">
              {gap}
            </p>
          ))}
        </div>
      )}
    </Panel>
  )
}

export default function AnalysisPage({
  runId,
  variants,
  variantsError,
  variantsLoading,
}) {
  const [catalogue, setCatalogue] = useState(null)
  const [chosen, setChosen] = useState(() => new Set())
  const [format, setFormat] = useState('svg')
  const [dpi, setDpi] = useState(300)
  const [transparent, setTransparent] = useState(false)
  const [rendering, setRendering] = useState(false)
  const [results, setResults] = useState(null)
  const [composite, setComposite] = useState(null)
  const [mode, setMode] = useState('separate')
  const [width, setWidth] = useState('double')
  const [pocket, setPocket] = useState(true)
  const [scene, setScene] = useState(null)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!runId) {
      setCatalogue(null)
      return
    }
    let cancelled = false
    setError('')
    setResults(null)
    api
      .figureCatalogue(runId)
      .then((data) => {
        if (cancelled) return
        setCatalogue(data)
        // Pre-select everything this run can actually draw: the common case
        // is wanting the set, not hunting for one.
        setChosen(new Set(data.figures.filter((f) => f.available).map((f) => f.key)))
      })
      .catch((exc) => !cancelled && setError(exc.message))

    // The pocket panel is drawn in the browser, so the scene it needs is
    // assembled up front rather than at assemble time, where a failure
    // would look like the figure having failed.
    bestPoseScene(runId)
      .then((data) => !cancelled && setScene(data))
      .catch(() => !cancelled && setScene(null))

    return () => {
      cancelled = true
    }
  }, [runId])

  const available = useMemo(
    () => (catalogue?.figures || []).filter((f) => f.available),
    [catalogue],
  )
  const unavailable = useMemo(
    () => (catalogue?.figures || []).filter((f) => !f.available),
    [catalogue],
  )

  const toggle = useCallback((key, on) => {
    setChosen((previous) => {
      const next = new Set(previous)
      if (on) next.add(key)
      else next.delete(key)
      return next
    })
  }, [])

  const isVector = (catalogue?.vector_formats || ['svg', 'pdf', 'eps']).includes(format)
  const canRenderPocket = Boolean(scene?.receptorPath && scene?.poses?.length)
  const panelCount = chosen.size + (mode === 'composite' && pocket && canRenderPocket ? 1 : 0)

  async function render() {
    setRendering(true)
    setError('')
    try {
      const payload = { keys: [...chosen], format, transparent }
      if (!isVector) payload.dpi = dpi
      if (mode === 'composite') {
        const images = []
        if (pocket && canRenderPocket) {
          // Rendered here because nothing on the Python side draws a
          // protein. Drawn on white at the panel's printed size, so it
          // sits beside the plotted panels rather than looking pasted in.
          const dataUrl = await renderToPng(
            scene,
            { ...DEFAULT_STYLE, background: 'paper', labelResidues: true },
            { widthPx: 1600, heightPx: 1300, zoom: 1.9 },
          )
          images.push({
            data: dataUrl,
            title: `${scene.label}${
              Number.isFinite(scene.affinity) ? ` · ${scene.affinity.toFixed(2)} kcal mol⁻¹` : ''
            }`,
            caption:
              `Top-scoring pose of ${scene.label} in the search box, with ` +
              'the contacted residues drawn as sticks. A docked pose, not ' +
              'an experimental one.',
          })
        }
        const data = await api.renderComposite(runId, {
          ...payload,
          width,
          images,
          name: `${runId}-figure`,
        })
        setComposite(data)
        setResults(null)
      } else {
        const data = await api.renderFigures(runId, payload)
        setResults(data.results)
        setComposite(null)
      }
    } catch (exc) {
      setError(exc.message)
    } finally {
      setRendering(false)
    }
  }

  if (!runId) {
    return (
      <Empty title="No run open" icon="▦">
        Open a finished run to build figures from it. Analysis reads the run's
        own tables, so nothing is recomputed and nothing is re-docked.
      </Empty>
    )
  }

  if (!catalogue && !error) {
    return <Spinner label="Reading the run's tables…" />
  }

  return (
    <div className="grid min-h-0 flex-1 grid-cols-1 gap-4 xl:grid-cols-[22rem_minmax(0,1fr)]">
      {/* What to draw. This column scrolls rather than dividing itself
          between its panels: once the receptor check joined methods,
          figures and output here, a flex column squeezed the figure list
          to a sliver. */}
      <div className="min-h-0 space-y-4 overflow-y-auto pr-1">
        <MethodsPanel runId={runId} />
        {/* The receptor check was a page of its own, restating a line the
            methods paragraph above already carries. It is provenance for
            this run, so it reads better beside the rest of it. */}
        <Panel
          title="Receptor check"
          subtitle="The docked sequence against its reference"
        >
          <VariantPanel
            data={variants}
            loading={variantsLoading}
            error={variantsError}
          />
        </Panel>
        <Panel
          title="Figures"
          subtitle={`${chosen.size} of ${available.length} selected`}
          actions={
            <div className="flex gap-1">
              <Button
                size="sm"
                variant="ghost"
                onClick={() => setChosen(new Set(available.map((f) => f.key)))}
              >
                All
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setChosen(new Set())}>
                None
              </Button>
            </div>
          }
          className="shrink-0"
          bodyClass="p-2 max-h-[22rem] overflow-auto"
        >
          <div className="space-y-0.5">
            {available.map((figure) => (
              <Checkbox
                key={figure.key}
                label={figure.title}
                hint={figure.description}
                checked={chosen.has(figure.key)}
                onChange={(on) => toggle(figure.key, on)}
              />
            ))}
          </div>

          {unavailable.length > 0 && (
            <div className="mt-3 border-t border-line pt-3">
              <p className="mb-1.5 px-2 text-2xs font-semibold uppercase tracking-wide text-ink-2">
                Not available in this run
              </p>
              {unavailable.map((figure) => (
                <div key={figure.key} className="px-2 py-1">
                  <p className="text-xs font-medium text-ink-2">{figure.title}</p>
                  <p className="text-2xs text-ink-3">needs {figure.needs}</p>
                </div>
              ))}
            </div>
          )}
        </Panel>

        <Panel title="Output">
          <div className="space-y-3">
            <Field label="Format" hint={FORMAT_NOTES[format]}>
              <Select value={format} onChange={(e) => setFormat(e.target.value)}>
                {(catalogue?.formats || ['svg']).map((f) => (
                  <option key={f} value={f}>
                    {f.toUpperCase()}
                  </option>
                ))}
              </Select>
            </Field>

            {!isVector && (
              <Field
                label="Resolution"
                hint="Vector formats ignore this; it only applies to raster output."
              >
                <Select value={dpi} onChange={(e) => setDpi(Number(e.target.value))}>
                  {DPI_CHOICES.map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </Select>
              </Field>
            )}

            <Field
              label="Assembly"
              hint="A manuscript carries one figure with panels a, b, c that the caption refers to — not a folder of separate plots."
            >
              <Select value={mode} onChange={(e) => setMode(e.target.value)}>
                <option value="separate">Separate files, one per figure</option>
                <option value="composite">One multi-panel figure</option>
              </Select>
            </Field>

            {mode === 'composite' && (
              <Checkbox
                label="Include the pocket view"
                hint={
                  canRenderPocket
                    ? `The top pose of ${scene.label} in the search box, rendered here and placed as a panel.`
                    : 'This run has no pose that can be drawn.'
                }
                checked={pocket && canRenderPocket}
                disabled={!canRenderPocket}
                onChange={setPocket}
              />
            )}

            {mode === 'composite' && (
              <Field
                label="Printed width"
                hint="Drawn at final size, so nothing is rescaled and the type stays at the size it was set."
              >
                <Select value={width} onChange={(e) => setWidth(e.target.value)}>
                  {WIDTH_CHOICES.map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </Select>
              </Field>
            )}

            <Checkbox
              label="Transparent background"
              hint="For a figure that will sit on a coloured slide."
              checked={transparent}
              onChange={setTransparent}
            />

            <Button
              variant="primary"
              size="lg"
              className="w-full"
              disabled={rendering || panelCount === 0}
              onClick={render}
            >
              {rendering
                ? 'Rendering…'
                : mode === 'composite'
                  ? `Assemble ${panelCount} panel${panelCount === 1 ? '' : 's'}`
                  : `Render ${chosen.size} figure${chosen.size === 1 ? '' : 's'}`}
            </Button>
          </div>
        </Panel>
      </div>

      {/* What came out */}
      <Panel
        title="Rendered figures"
        subtitle={
          composite
            ? `${composite.panels.length} panels, ${composite.width_mm} × ${composite.height_mm} mm`
            : results
              ? `${results.filter((r) => r.ok).length} drawn into the run's figures/ folder`
              : 'Choose figures on the left, then render'
        }
        className="min-h-0"
      >
        {error && (
          <Note tone="bad" className="mb-3">
            {error}
          </Note>
        )}

        {!results && !composite && !error && (
          <Empty title="Nothing rendered yet" icon="▧">
            Every figure is drawn from this run's own tables and carries its
            caveat printed on it, so the caution travels with the file.
          </Empty>
        )}

        {composite && <CompositeCard result={composite} />}

        {results && (
          <div className="space-y-4">
            {results.map((result) => (
              <FigureCard key={result.key} result={result} />
            ))}
          </div>
        )}
      </Panel>
    </div>
  )
}

function FigureCard({ result }) {
  const [saved, setSaved] = useState('')
  const [zoomed, setZoomed] = useState(false)

  if (!result.ok) {
    return (
      <div className="rounded-xl border border-line bg-surface-2 p-3">
        <p className="text-xs font-semibold text-ink-1">{result.title}</p>
        <p className="mt-1 text-xs text-bad">{result.error}</p>
      </div>
    )
  }

  const url = api.figureUrl(result.path)
  const previewable = ['svg', 'png'].includes(result.format)
  const filename = `${result.key}.${result.format}`

  // Never an <a download>: in the native window that navigates away from
  // the app and there is no way back. The file is already on disk, so
  // saving is a copy the server performs behind a native dialog.
  async function save() {
    try {
      const outcome = await saveServerFile(result.path, filename)
      setSaved(outcome.cancelled ? '' : outcome.path || filename)
    } catch (exc) {
      setSaved('')
      console.error(exc)
    }
  }

  const meta = `${result.format.toUpperCase()}${
    result.vector ? ' · vector' : ` · ${result.dpi} dpi`
  } · ${(result.bytes / 1024).toFixed(0)} kB`

  return (
    <figure className="overflow-hidden rounded-xl border border-line bg-surface-1">
      <figcaption className="flex items-start justify-between gap-3 border-b border-line px-3 py-2">
        <div className="min-w-0">
          <p className="text-xs font-semibold text-ink-1">{result.title}</p>
          <p className="mt-0.5 text-2xs text-ink-2">{meta}</p>
          {saved && (
            <p className="mt-0.5 truncate text-2xs text-good">Saved to {saved}</p>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          {previewable && (
            <Button size="sm" variant="ghost" onClick={() => setZoomed(true)}>
              Enlarge
            </Button>
          )}
          <Button size="sm" variant="ghost" onClick={() => reveal(result.path)}>
            Show file
          </Button>
          <Button size="sm" onClick={save}>
            Save as…
          </Button>
        </div>
      </figcaption>

      {previewable ? (
        <button
          type="button"
          onClick={() => setZoomed(true)}
          className="figure-surface block w-full cursor-zoom-in p-2"
          title="Click to enlarge"
        >
          <img
            src={url}
            alt={result.caption || result.title}
            className="mx-auto block max-h-[26rem] w-auto max-w-full"
          />
        </button>
      ) : (
        <div className="px-3 py-6 text-center text-xs text-ink-2">
          {result.format.toUpperCase()} does not preview in a browser. The file
          is written and ready to save.
        </div>
      )}

      {result.caption && (
        <p className="border-t border-line px-3 py-2 text-xs leading-relaxed text-ink-2">
          {result.caption}
        </p>
      )}

      {zoomed && (
        <Lightbox
          title={result.title}
          subtitle={meta}
          onClose={() => setZoomed(false)}
          actions={
            <Button size="sm" onClick={save}>
              Save as…
            </Button>
          }
        >
          <img
            src={url}
            alt={result.caption || result.title}
            className="mx-auto block h-auto w-full max-w-5xl"
          />
          {result.caption && (
            <p className="mx-auto mt-3 max-w-3xl text-center text-xs leading-relaxed text-ink-2">
              {result.caption}
            </p>
          )}
        </Lightbox>
      )}
    </figure>
  )
}

/**
 * A finished multi-panel figure.
 *
 * The caption is shown as selectable text, not as a note, because it is
 * meant to be copied into a manuscript: it already names each panel by its
 * letter and carries the caveats the panels would otherwise have printed
 * on themselves.
 */
function CompositeCard({ result }) {
  const [saved, setSaved] = useState('')
  const [zoomed, setZoomed] = useState(false)
  const [copied, setCopied] = useState(false)

  const url = api.figureUrl(result.path)
  const previewable = ['svg', 'png'].includes(result.format)
  const filename = result.path.split('/').pop()

  async function save() {
    try {
      const outcome = await saveServerFile(result.path, filename)
      setSaved(outcome.cancelled ? '' : outcome.path || filename)
    } catch (exc) {
      setSaved('')
      console.error(exc)
    }
  }

  async function copyCaption() {
    try {
      await navigator.clipboard.writeText(result.caption)
      setCopied(true)
      setTimeout(() => setCopied(false), 2000)
    } catch {
      /* a window without clipboard permission: the text is selectable anyway */
    }
  }

  const meta = `${result.format.toUpperCase()}${
    result.vector ? ' · vector' : ` · ${result.dpi} dpi`
  } · ${result.width_mm} × ${result.height_mm} mm · ${(result.bytes / 1024).toFixed(0)} kB`

  return (
    <figure className="overflow-hidden rounded-xl border border-line bg-surface-1">
      <figcaption className="flex items-start justify-between gap-3 border-b border-line px-3 py-2">
        <div className="min-w-0">
          <p className="text-xs font-semibold text-ink-1">
            {result.panels.map((p) => p.letter).join(' · ')}
          </p>
          <p className="mt-0.5 text-2xs text-ink-2">{meta}</p>
          {saved && (
            <p className="mt-0.5 truncate text-2xs text-good">Saved to {saved}</p>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          {previewable && (
            <Button size="sm" variant="ghost" onClick={() => setZoomed(true)}>
              Enlarge
            </Button>
          )}
          <Button size="sm" variant="ghost" onClick={() => reveal(result.path)}>
            Show file
          </Button>
          <Button size="sm" onClick={save}>
            Save as…
          </Button>
        </div>
      </figcaption>

      {previewable ? (
        <button
          type="button"
          onClick={() => setZoomed(true)}
          className="figure-surface block w-full cursor-zoom-in p-2"
          title="Click to enlarge"
        >
          <img
            src={url}
            alt="Assembled multi-panel figure"
            className="mx-auto block max-h-[30rem] w-auto max-w-full"
          />
        </button>
      ) : (
        <div className="px-3 py-6 text-center text-xs text-ink-2">
          {result.format.toUpperCase()} does not preview in a browser. The file
          is written and ready to save.
        </div>
      )}

      {result.notes?.length > 0 && (
        <div className="border-t border-line px-3 py-2">
          {result.notes.map((note) => (
            <p key={note} className="text-2xs text-warn">
              {note}
            </p>
          ))}
        </div>
      )}

      <div className="border-t border-line px-3 py-2">
        <div className="mb-1 flex items-center justify-between">
          <span className="text-2xs font-semibold uppercase tracking-wide text-ink-3">
            Caption
          </span>
          <Button size="sm" variant="ghost" onClick={copyCaption}>
            {copied ? 'Copied' : 'Copy'}
          </Button>
        </div>
        <p className="select-text text-xs leading-relaxed text-ink-2">
          {result.caption}
        </p>
      </div>

      {zoomed && (
        <Lightbox
          title="Multi-panel figure"
          subtitle={meta}
          onClose={() => setZoomed(false)}
          actions={
            <Button size="sm" onClick={save}>
              Save as…
            </Button>
          }
        >
          <img
            src={url}
            alt="Assembled multi-panel figure"
            className="mx-auto block h-auto w-full max-w-5xl"
          />
          <p className="mx-auto mt-3 max-w-4xl select-text text-xs leading-relaxed text-ink-2">
            {result.caption}
          </p>
        </Lightbox>
      )}
    </figure>
  )
}
