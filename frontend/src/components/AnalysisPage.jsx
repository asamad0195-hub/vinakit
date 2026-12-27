import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { api } from '../api'
import { Button, Checkbox, Empty, Field, Note, Panel, Select, Spinner, cx } from './ui'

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
        <MethodsPanel runId={runId} />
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

  return (
    <figure className="overflow-hidden rounded-xl border border-line bg-surface-1">
      <figcaption className="flex items-start justify-between gap-3 border-b border-line px-3 py-2">
        <div className="min-w-0">
          <p className="text-xs font-semibold text-ink-1">{result.title}</p>
          <p className="mt-0.5 text-2xs text-ink-2">
            {result.format.toUpperCase()}
            {result.vector ? ' · vector' : ` · ${result.dpi} dpi`}
            {' · '}
            {(result.bytes / 1024).toFixed(0)} kB
          </p>
        </div>
        <a href={url} download>
          <Button size="sm">Download</Button>
        </a>
      </figcaption>

      {previewable ? (
        <div className="figure-surface p-2">
          <img
            src={url}
            alt={result.caption || result.title}
            className="mx-auto block max-h-[26rem] w-auto max-w-full"
          />
        </div>
      ) : (
        <div className="px-3 py-6 text-center text-xs text-ink-2">
          {result.format.toUpperCase()} does not preview in a browser. The file
          is written and ready to download.
        </div>
      )}

      {result.caption && (
        <p className="border-t border-line px-3 py-2 text-xs leading-relaxed text-ink-2">
          {result.caption}
        </p>
      )}
    </figure>
  )
}
