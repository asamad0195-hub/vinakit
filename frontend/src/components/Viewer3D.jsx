import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import * as $3Dmol from '3dmol'
import {
  Button,
  Checkbox,
  Empty,
  Field,
  Lightbox,
  Note,
  Select,
  Spinner,
  cx,
} from './ui.jsx'
import { saveDataUrl } from '../save.js'
import {
  BACKGROUNDS,
  CARTOON_SCHEMES,
  DEFAULT_STYLE,
  drawScene,
  frameScene,
  renderToPng,
} from '../viewerScene.js'

const STORE_KEY = 'vinakit-viewer-style'

function loadStyle() {
  try {
    const stored = JSON.parse(localStorage.getItem(STORE_KEY) || '{}')
    return { ...DEFAULT_STYLE, ...stored, poseColours: stored.poseColours || DEFAULT_STYLE.poseColours }
  } catch {
    return { ...DEFAULT_STYLE }
  }
}

/**
 * Interactive 3D view of the pocket.
 *
 * Shows the receptor, any number of docked poses, the co-crystal ligand
 * for comparison, and the search box. The box is drawn because a pose
 * touching a box face is not a result -- Vina discards whatever protrudes,
 * so the conformation on screen may be a truncation rather than a
 * preference, and that is invisible without the box.
 *
 * Used both for a finished run and as a live preview while a binding site
 * is being chosen, which is why the scene is a prop rather than being read
 * from a run.
 */
export default function Viewer3D({
  receptorPath,
  poses = [],
  crystalPath,
  box,
  highlightResidues = [],
  interactionLines = [],
  title = 'structure',
  emptyHint = 'Run a screen, or open a previous run, to inspect its poses here.',
  compact = false,
}) {
  const hostRef = useRef(null)
  const viewerRef = useRef(null)
  const [status, setStatus] = useState('idle')
  const [error, setError] = useState('')
  const [style, setStyle] = useState(loadStyle)
  const [showStyle, setShowStyle] = useState(false)
  const [showExport, setShowExport] = useState(false)
  // Full screen is a CSS change on the same element, not a second viewer
  // in a modal. Moving the canvas into a portal would unmount it, and the
  // structure -- megabytes of PDB for a large receptor -- would be
  // downloaded and re-parsed every time the button was pressed, throwing
  // away the camera with it.
  const [expanded, setExpanded] = useState(false)

  // The effect below must not depend on array identity.
  //
  // `poses` and `highlightResidues` are rebuilt by the parent on every
  // render, so listing them directly made the dependency list differ every
  // time. The effect sets status, status causes a render, the render makes
  // new arrays, and the structure was re-downloaded and the whole scene
  // rebuilt in a loop for as long as the page was open. Comparing their
  // contents instead breaks that cycle.
  const posesKey = JSON.stringify(poses.map((p) => [p.path, p.label]))
  const residuesKey = JSON.stringify(highlightResidues)
  const linesKey = JSON.stringify(
    interactionLines.map((l) => [l.residue, l.kind, l.distance]),
  )
  const boxKey = JSON.stringify(box || null)
  const styleKey = JSON.stringify(style)

  const scene = useMemo(
    () => ({ receptorPath, poses, crystalPath, box, highlightResidues, interactionLines }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [receptorPath, posesKey, crystalPath, boxKey, residuesKey, linesKey],
  )

  useEffect(() => {
    try {
      localStorage.setItem(STORE_KEY, JSON.stringify(style))
    } catch {
      /* a full or disabled store must not break the viewer */
    }
  }, [styleKey])

  // Create the viewer once.
  useEffect(() => {
    if (!hostRef.current || viewerRef.current) return undefined
    viewerRef.current = $3Dmol.createViewer(hostRef.current, {
      backgroundColor: BACKGROUNDS[style.background]?.colour || BACKGROUNDS.dark.colour,
      antialias: true,
    })
    return () => {
      try {
        viewerRef.current?.clear()
      } catch {
        /* the canvas may already be gone during teardown */
      }
      viewerRef.current = null
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // Which scene was last framed. The camera is only reset when the thing
  // being shown changes; restyling keeps it. Re-framing on every style
  // change threw away the user's rotation each time a colour was picked or
  // an opacity slider moved, which is what made the colour controls feel
  // broken rather than slow.
  const framedRef = useRef(null)
  // The models the last draw produced, so Recentre can frame them without
  // redrawing the scene.
  const ligandModelsRef = useRef([])

  useEffect(() => {
    const viewer = viewerRef.current
    if (!viewer || !receptorPath) return undefined
    let cancelled = false

    // A colour input fires continuously while the picker is dragged, and
    // each change rebuilds the scene -- with a surface on, that is seconds
    // of work per frame. Style changes are coalesced; a scene change is
    // drawn at once because it is a different structure.
    const sceneChanged = framedRef.current !== scene
    const delay = sceneChanged ? 0 : 120

    const timer = setTimeout(() => {
      ;(async () => {
        setStatus('loading')
        setError('')
        // Hold the camera across a restyle so the view does not jump.
        const keptView = sceneChanged ? null : currentView()
        try {
          const ligandModels = await drawScene(viewer, scene, style, {
            isCancelled: () => cancelled,
          })
          if (cancelled) return
          ligandModelsRef.current = ligandModels
          if (keptView) {
            viewer.setView(keptView)
          } else {
            frameScene(viewer, ligandModels, box, highlightResidues)
            framedRef.current = scene
          }
          viewer.render()
          setStatus('ready')
        } catch (exc) {
          if (!cancelled) {
            setError(String(exc.message || exc))
            setStatus('error')
          }
        }
      })()
    }, delay)

    return () => {
      cancelled = true
      clearTimeout(timer)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scene, styleKey])

  // 3Dmol sizes its canvas to the container at creation and does not watch
  // it afterwards, so a container that changes size leaves the scene drawn
  // at the old one -- stretched, or with the molecule off to one side.
  // Watching the element covers every way that happens: full screen, the
  // page's own size control, a hidden panel coming back, a window resize.
  useEffect(() => {
    const host = hostRef.current
    if (!host || typeof ResizeObserver === 'undefined') return undefined
    let timer = null
    const observer = new ResizeObserver(() => {
      clearTimeout(timer)
      timer = setTimeout(() => {
        try {
          viewerRef.current?.resize()
          viewerRef.current?.render()
        } catch {
          /* the canvas may be gone mid-teardown */
        }
      }, 60)
    })
    observer.observe(host)
    return () => {
      clearTimeout(timer)
      observer.disconnect()
    }
  }, [])

  useEffect(() => {
    if (!expanded) return undefined
    function onKey(event) {
      if (event.key === 'Escape') setExpanded(false)
    }
    document.addEventListener('keydown', onKey)
    const previous = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      document.removeEventListener('keydown', onKey)
      document.body.style.overflow = previous
    }
  }, [expanded])

  const set = useCallback((patch) => setStyle((s) => ({ ...s, ...patch })), [])

  const currentView = () => {
    try {
      return viewerRef.current?.getView()
    } catch {
      return undefined
    }
  }

  const toggle = (active, label, onClick) => (
    <Button size="sm" variant={active ? 'primary' : 'ghost'} onClick={onClick}>
      {label}
    </Button>
  )

  // The interaction types actually drawn, with the colour each falls
  // back to, so the panel offers a swatch per type on screen.
  const interactionKinds = useMemo(() => {
    const seen = new Map()
    for (const line of interactionLines) {
      if (!seen.has(line.kind)) {
        seen.set(line.kind, { kind: line.kind, label: line.type_label || line.kind, fallback: line.colour })
      }
    }
    return [...seen.values()]
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [linesKey])

  const canvasColour = BACKGROUNDS[style.background]?.colour || BACKGROUNDS.dark.colour

  return (
    <div
      className={cx(
        'overflow-hidden border border-line',
        expanded
          ? 'fixed inset-0 z-50 rounded-none'
          : 'relative h-full w-full rounded-xl',
      )}
      style={{
        background: canvasColour,
        minHeight: expanded ? undefined : compact ? '16rem' : '22rem',
      }}
    >
      <div ref={hostRef} className="absolute inset-0" />

      {!receptorPath && (
        <div className="absolute inset-0">
          <Empty title="No structure loaded" icon="⬡">
            {emptyHint}
          </Empty>
        </div>
      )}

      {status === 'loading' && (
        <div className="absolute left-3 top-3 rounded-lg bg-surface-1 px-3 py-2">
          <Spinner label="Loading structure" />
        </div>
      )}
      {status === 'error' && (
        <div className="absolute left-3 top-3 max-w-sm rounded-lg border border-bad/40 bg-surface-1 px-3 py-2 text-2xs text-bad">
          {error}
        </div>
      )}

      {receptorPath && (
        <div className="absolute bottom-3 left-3 flex flex-wrap items-center gap-1.5 rounded-xl border border-line bg-surface-1 p-1.5 backdrop-blur">
          {toggle(style.representation === 'cartoon', 'Cartoon', () =>
            set({
              representation: style.representation === 'cartoon' ? 'hidden' : 'cartoon',
            }),
          )}
          {toggle(style.surface, 'Surface', () => set({ surface: !style.surface }))}
          {highlightResidues.length > 0 &&
            toggle(style.showContacts, 'Contacts', () =>
              set({ showContacts: !style.showContacts }),
            )}
          {interactionLines.length > 0 &&
            toggle(style.showInteractions, 'Interactions', () =>
              set({ showInteractions: !style.showInteractions }),
            )}
          {box && toggle(style.showBox, 'Search box', () => set({ showBox: !style.showBox }))}
          {crystalPath &&
            toggle(style.showCrystal, 'Crystal ligand', () =>
              set({ showCrystal: !style.showCrystal }),
            )}
          <span className="mx-0.5 h-4 w-px bg-line" />
          <Button
            size="sm"
            variant="ghost"
            title="Recentre on the poses"
            onClick={() => {
              const viewer = viewerRef.current
              if (!viewer) return
              frameScene(viewer, ligandModelsRef.current, box, highlightResidues)
              viewer.render()
            }}
          >
            Recentre
          </Button>
          {toggle(showStyle, 'Colours', () => setShowStyle((v) => !v))}
          <Button size="sm" variant="ghost" onClick={() => setShowExport(true)}>
            Export image
          </Button>
          <span className="mx-0.5 h-4 w-px bg-line" />
          <Button
            size="sm"
            variant={expanded ? 'primary' : 'ghost'}
            title={expanded ? 'Back to the page (Esc)' : 'Fill the window'}
            onClick={() => setExpanded((v) => !v)}
          >
            {expanded ? 'Minimise ⤡' : 'Enlarge ⤢'}
          </Button>
        </div>
      )}

      {(poses.length > 0 || (crystalPath && style.showCrystal)) && (
        <div className="absolute right-3 top-3 space-y-1 rounded-xl border border-line bg-surface-1 px-3 py-2 backdrop-blur">
          {poses.map((pose, index) => (
            <LegendRow
              key={pose.path}
              colour={style.poseColours[index % style.poseColours.length]}
              label={pose.label}
            />
          ))}
          {crystalPath && style.showCrystal && (
            <LegendRow colour={style.crystalColour} label="crystal pose" dashed />
          )}
        </div>
      )}

      {showStyle && (
        <StylePanel
          style={style}
          set={set}
          poseCount={poses.length}
          interactionKinds={interactionKinds}
          onClose={() => setShowStyle(false)}
          onReset={() => setStyle({ ...DEFAULT_STYLE })}
        />
      )}

      {showExport && (
        <ExportDialog
          scene={scene}
          style={style}
          title={title}
          view={currentView()}
          onClose={() => setShowExport(false)}
        />
      )}
    </div>
  )
}

/**
 * Colours that can be picked without a native dialog.
 *
 * `input[type=color]` opens the operating system's colour picker, and an
 * embedded webview does not always have one to open: on Windows, inside
 * the pywebview window, clicking the swatch can do nothing at all, which
 * is what "the colour change does not work in the 3D plot" turned out to
 * be. It works in a browser on the same machine, so the markup was never
 * the problem -- the dependency on a platform dialog was.
 *
 * These are chosen for structures on a dark canvas: distinguishable from
 * each other, and none so dark that a cartoon disappears into the
 * background. The native picker is still offered underneath for anyone
 * who wants a colour that is not here, on a platform that can show it.
 */
const PRESETS = [
  ['#4a6c9b', 'slate'],
  ['#8a94a6', 'grey'],
  ['#e8edf4', 'bone'],
  ['#5ac47d', 'green'],
  ['#4cc9d9', 'cyan'],
  ['#3b82f6', 'blue'],
  ['#8b7cf6', 'violet'],
  ['#d264c0', 'magenta'],
  ['#e05a5a', 'red'],
  ['#f5b547', 'amber'],
  ['#e8d44a', 'yellow'],
  ['#b0855a', 'tan'],
]

function Swatch({ label, value, onChange }) {
  // The typed value is kept locally while it is being edited: committing
  // every keystroke would send "#f" to the viewer and repaint the scene
  // black halfway through typing a colour.
  const [draft, setDraft] = useState(value)
  const [open, setOpen] = useState(false)

  useEffect(() => setDraft(value), [value])

  // Close on Escape or a click elsewhere, the way every other transient
  // surface in the app does.
  useEffect(() => {
    if (!open) return undefined
    const onKey = (event) => {
      if (event.key === 'Escape') setOpen(false)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open])

  function type(next) {
    setDraft(next)
    if (/^#[0-9a-fA-F]{6}$/.test(next)) onChange(next)
  }

  return (
    <div className="relative flex items-center justify-between gap-2 text-2xs text-ink-1">
      <span className="min-w-0 flex-1 truncate">{label}</span>
      <input
        type="text"
        value={draft}
        spellCheck={false}
        onChange={(event) => type(event.target.value.trim())}
        onBlur={() => setDraft(value)}
        aria-label={`${label}, hex value`}
        className="w-[4.5rem] rounded border border-line bg-surface-2 px-1.5 py-0.5 text-center font-mono text-2xs text-ink-1 outline-none focus:border-accent"
      />
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-label={`${label}, choose a colour`}
        aria-expanded={open}
        title="Choose a colour"
        className="settle h-6 w-8 shrink-0 rounded border border-line-strong"
        style={{ background: value }}
      />

      {open && (
        <>
          {/* Catches the click that dismisses, without blocking the page. */}
          <div
            className="fixed inset-0 z-20"
            onClick={() => setOpen(false)}
            aria-hidden="true"
          />
          <div className="palette-in absolute right-0 top-7 z-30 w-44 rounded-xl border border-line-strong bg-surface-1 p-2 shadow-2xl">
            <div className="grid grid-cols-6 gap-1">
              {PRESETS.map(([colour, name]) => (
                <button
                  key={colour}
                  type="button"
                  title={name}
                  aria-label={name}
                  onClick={() => {
                    onChange(colour)
                    setOpen(false)
                  }}
                  className={cx(
                    'settle h-5 w-5 rounded border',
                    colour.toLowerCase() === String(value).toLowerCase()
                      ? 'border-accent ring-2 ring-accent/40'
                      : 'border-line hover:border-line-strong',
                  )}
                  style={{ background: colour }}
                />
              ))}
            </div>
            <label className="mt-2 flex items-center gap-2 border-t border-line pt-2 text-2xs text-ink-2">
              <input
                type="color"
                value={value}
                onChange={(event) => onChange(event.target.value)}
                aria-label={`${label}, system colour picker`}
                className="h-5 w-7 shrink-0 cursor-pointer rounded border border-line bg-transparent p-0"
              />
              Any colour
            </label>
          </div>
        </>
      )}
    </div>
  )
}

function Slider({ label, value, onChange, min = 0, max = 1, step = 0.05 }) {
  return (
    <label className="block text-2xs text-ink-1">
      <span className="flex justify-between">
        <span>{label}</span>
        <span className="font-mono text-ink-2">{Number(value).toFixed(2)}</span>
      </span>
      <input
        type="range"
        min={min}
        max={max}
        step={step}
        value={value}
        onChange={(event) => onChange(Number(event.target.value))}
        className="mt-1 w-full accent-accent"
      />
    </label>
  )
}

// Carbon colour for the contact sticks. The heteroatoms keep their
// conventional colours in every case; only carbon changes, which is the
// convention these schemes exist for.
const CONTACT_SCHEMES = [
  ['cyanCarbon', 'Cyan carbons'],
  ['greenCarbon', 'Green carbons'],
  ['yellowCarbon', 'Yellow carbons'],
  ['whiteCarbon', 'White carbons'],
  ['magentaCarbon', 'Magenta carbons'],
  ['orangeCarbon', 'Orange carbons'],
]

function StylePanel({ style, set, poseCount, interactionKinds = [], onClose, onReset }) {
  // The panel holds more rows than a half-height viewer is tall, and the
  // viewer clips what overflows it. Left to grow, the panel ran off the
  // top of the canvas and took the protein colour controls with it --
  // present in the page, and impossible to reach. So it is capped to the
  // space it has and scrolls, with the header pinned so Done never goes
  // the same way.
  return (
    <div className="absolute bottom-16 left-3 z-10 flex max-h-[calc(100%-5.5rem)] w-64 flex-col rounded-xl border border-line bg-surface-0 shadow-xl">
      <div className="flex shrink-0 items-center justify-between border-b border-line px-3 py-2">
        <p className="text-xs font-semibold text-ink-1">Appearance</p>
        <Button size="sm" variant="ghost" onClick={onClose}>
          Done
        </Button>
      </div>
      <div className="min-h-0 flex-1 space-y-3 overflow-y-auto p-3">

      <Field label="Protein colouring">
        <Select
          value={style.cartoonScheme}
          onChange={(event) => set({ cartoonScheme: event.target.value })}
        >
          {CARTOON_SCHEMES.map(([key, label]) => (
            <option key={key} value={key}>
              {label}
            </option>
          ))}
        </Select>
      </Field>
      {style.cartoonScheme === 'solid' && (
        <Swatch
          label="Protein"
          value={style.cartoonColour}
          onChange={(cartoonColour) => set({ cartoonColour })}
        />
      )}
      <Slider
        label="Protein opacity"
        value={style.cartoonOpacity}
        onChange={(cartoonOpacity) => set({ cartoonOpacity })}
        min={0.1}
        max={1}
      />

      {style.surface && (
        <>
          <Swatch
            label="Surface"
            value={style.surfaceColour}
            onChange={(surfaceColour) => set({ surfaceColour })}
          />
          <Slider
            label="Surface opacity"
            value={style.surfaceOpacity}
            onChange={(surfaceOpacity) => set({ surfaceOpacity })}
            min={0.1}
            max={1}
          />
        </>
      )}

      {Array.from({ length: Math.min(poseCount, 6) }).map((_, index) => (
        <Swatch
          key={index}
          label={`Pose ${index + 1}`}
          value={style.poseColours[index]}
          onChange={(colour) => {
            const poseColours = [...style.poseColours]
            poseColours[index] = colour
            set({ poseColours })
          }}
        />
      ))}

      <Swatch
        label="Crystal ligand"
        value={style.crystalColour}
        onChange={(crystalColour) => set({ crystalColour })}
      />
      <Swatch label="Search box" value={style.boxColour} onChange={(boxColour) => set({ boxColour })} />

      <Checkbox
        label="Outlines"
        hint="PyMOL's ray_trace_mode 1 — edges stay legible at print size"
        checked={style.outline}
        onChange={(outline) => set({ outline })}
      />
      {style.outline && (
        <Slider
          label="Outline weight"
          value={style.outlineWidth}
          onChange={(outlineWidth) => set({ outlineWidth })}
          min={0.02}
          max={0.2}
          step={0.01}
        />
      )}
      <Slider
        label="Ribbon thickness"
        value={style.cartoonThickness}
        onChange={(cartoonThickness) => set({ cartoonThickness })}
        min={0.1}
        max={1}
        step={0.05}
      />

      <Field label="Contact residues">
        <Select
          value={style.contactScheme}
          onChange={(event) => set({ contactScheme: event.target.value })}
        >
          {CONTACT_SCHEMES.map(([key, label]) => (
            <option key={key} value={key}>
              {label}
            </option>
          ))}
        </Select>
      </Field>
      <Checkbox
        label="Label contact residues"
        hint="Shown when a pose touches 16 or fewer"
        checked={style.labelResidues}
        onChange={(labelResidues) => set({ labelResidues })}
      />
      {interactionKinds.length > 0 && (
        <div className="space-y-2 rounded-lg border border-line bg-surface-1 p-2">
          <p className="text-2xs font-semibold uppercase tracking-wider text-ink-2">
            Dashed interaction lines
          </p>
          <Slider
            label="Thickness"
            value={style.interactionWidth}
            onChange={(interactionWidth) => set({ interactionWidth })}
            min={0.03}
            max={0.22}
            step={0.01}
          />
          <Field label="Colour">
            <Select
              value={style.interactionColourMode}
              onChange={(event) => set({ interactionColourMode: event.target.value })}
            >
              <option value="type">One per interaction type</option>
              <option value="one">One colour for all</option>
            </Select>
          </Field>
          {style.interactionColourMode === 'one' ? (
            <Swatch
              label="All lines"
              value={style.interactionColour}
              onChange={(interactionColour) => set({ interactionColour })}
            />
          ) : (
            interactionKinds.map(({ kind, label, fallback }) => (
              <Swatch
                key={kind}
                label={label}
                value={(style.interactionColours || {})[kind] || fallback}
                onChange={(colour) =>
                  set({ interactionColours: { ...(style.interactionColours || {}), [kind]: colour } })
                }
              />
            ))
          )}
          <Checkbox
            label="Show the distance"
            hint="The measured length of each line, in angstroms"
            checked={style.labelDistances}
            onChange={(labelDistances) => set({ labelDistances })}
          />
          <Button
            size="sm"
            variant="ghost"
            className="w-full"
            onClick={() =>
              set({
                interactionColourMode: 'type',
                interactionColours: {},
                interactionWidth: DEFAULT_STYLE.interactionWidth,
              })
            }
          >
            Reset line colours
          </Button>
        </div>
      )}

      <Field label="Background">
        <Select
          value={style.background}
          onChange={(event) => set({ background: event.target.value })}
        >
          {Object.entries(BACKGROUNDS).map(([key, value]) => (
            <option key={key} value={key}>
              {value.label}
            </option>
          ))}
        </Select>
      </Field>

      <Button size="sm" variant="ghost" className="w-full" onClick={onReset}>
        Reset to defaults
      </Button>
      </div>
    </div>
  )
}

// Journal column widths. A figure drawn at the width it will be printed
// needs no rescaling, which is what keeps line weights and type sizes
// honest once it is placed.
const WIDTHS = [
  ['89', 'Single column · 89 mm'],
  ['120', 'Intermediate · 120 mm'],
  ['183', 'Double column · 183 mm'],
  ['247', 'Full page · 247 mm'],
]

const MAX_PIXELS = 36e6 // about 6000 x 6000; beyond this WebGL contexts start failing

function ExportDialog({ scene, style, title, view, onClose }) {
  const [widthMm, setWidthMm] = useState('183')
  const [dpi, setDpi] = useState('300')
  const [aspect, setAspect] = useState('4:3')
  const [busy, setBusy] = useState(false)
  const [saved, setSaved] = useState('')
  const [error, setError] = useState('')

  const [aw, ah] = aspect.split(':').map(Number)
  const widthPx = Math.round((Number(widthMm) / 25.4) * Number(dpi))
  const heightPx = Math.round((widthPx * ah) / aw)
  const tooBig = widthPx * heightPx > MAX_PIXELS

  async function run() {
    setBusy(true)
    setError('')
    setSaved('')
    try {
      const dataUrl = await renderToPng(scene, style, { widthPx, heightPx, view })
      const name = `${title.replace(/[^\w.-]+/g, '_')}_${widthMm}mm_${dpi}dpi.png`
      const outcome = await saveDataUrl(dataUrl, name)
      setSaved(outcome.cancelled ? '' : outcome.path || name)
    } catch (exc) {
      setError(String(exc.message || exc))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Lightbox
      title="Export the 3D view"
      subtitle="Rendered at the size it will be printed, from the camera on screen"
      onClose={onClose}
    >
      <div className="mx-auto max-w-md space-y-3">
        <Field label="Width" hint="The printed width. Drawing at final size keeps line weights true.">
          <Select value={widthMm} onChange={(event) => setWidthMm(event.target.value)}>
            {WIDTHS.map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </Select>
        </Field>

        <Field label="Resolution" hint="300 dpi is the usual minimum; 600 for line-heavy figures.">
          <Select value={dpi} onChange={(event) => setDpi(event.target.value)}>
            <option value="150">150 dpi — drafts and slides</option>
            <option value="300">300 dpi — journal minimum</option>
            <option value="600">600 dpi — line art</option>
          </Select>
        </Field>

        <Field label="Shape">
          <Select value={aspect} onChange={(event) => setAspect(event.target.value)}>
            <option value="4:3">Landscape 4:3</option>
            <option value="1:1">Square</option>
            <option value="3:4">Portrait 3:4</option>
            <option value="16:9">Wide 16:9</option>
          </Select>
        </Field>

        <p className="text-2xs text-ink-2">
          Output: {widthPx} × {heightPx} px
          {style.background === 'transparent' && ' · transparent background'}
        </p>

        {tooBig && (
          <Note tone="warn">
            {widthPx} × {heightPx} px is past what a WebGL canvas reliably
            allocates. Lower the resolution or the width, or the render will
            come back blank.
          </Note>
        )}

        <Note tone="plain">
          The camera, colours and representation are taken from the view
          behind this dialog, so what you framed is what is written.
        </Note>

        {saved && <Note tone="good">Saved to {saved}</Note>}
        {error && <Note tone="bad">{error}</Note>}

        <Button className="w-full" variant="primary" onClick={run} disabled={busy || tooBig}>
          {busy ? 'Rendering…' : 'Render and save PNG'}
        </Button>
      </div>
    </Lightbox>
  )
}

function LegendRow({ colour, label, dashed }) {
  return (
    <div className="flex items-center gap-2 text-2xs text-ink-1">
      <span
        className={cx('h-0.5 w-5 rounded-full')}
        style={{
          background: dashed
            ? `repeating-linear-gradient(90deg, ${colour} 0 4px, transparent 4px 7px)`
            : colour,
        }}
      />
      <span className="font-mono">{label}</span>
    </div>
  )
}
