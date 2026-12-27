import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { api } from '../api'
import { Button, Checkbox, Empty, Field, Lightbox, Note, Panel, Select, Spinner, cx } from './ui'
import { reveal, saveServerFile } from '../save.js'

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

export default function AnalysisPage({ runId }) {
  const [catalogue, setCatalogue] = useState(null)
  const [chosen, setChosen] = useState(() => new Set())
  const [format, setFormat] = useState('svg')
  const [dpi, setDpi] = useState(300)
  const [transparent, setTransparent] = useState(false)
  const [rendering, setRendering] = useState(false)
  const [results, setResults] = useState(null)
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

  async function render() {
    setRendering(true)
    setError('')
    try {
      const payload = { keys: [...chosen], format, transparent }
      if (!isVector) payload.dpi = dpi
      const data = await api.renderFigures(runId, payload)
      setResults(data.results)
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
      {/* What to draw */}
      <div className="flex min-h-0 flex-col gap-4">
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
          className="min-h-0 flex-1"
          bodyClass="p-2"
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
              disabled={rendering || chosen.size === 0}
              onClick={render}
            >
              {rendering
                ? 'Rendering…'
                : `Render ${chosen.size} figure${chosen.size === 1 ? '' : 's'}`}
            </Button>
          </div>
        </Panel>
      </div>

      {/* What came out */}
      <Panel
        title="Rendered figures"
        subtitle={
          results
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

        {!results && !error && (
          <Empty title="Nothing rendered yet" icon="▧">
            Every figure is drawn from this run's own tables and carries its
            caveat printed on it, so the caution travels with the file.
          </Empty>
        )}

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
