import React, { useEffect, useRef, useState } from 'react'
import * as $3Dmol from '3dmol'
import { api } from '../api.js'
import { Button, Empty, Spinner, cx } from './ui.jsx'

// Colours match the 2D diagram's palette so a residue reads the same in
// both views.
const CRYSTAL_COLOUR = '#f5b547'
const POSE_COLOURS = ['#4cc9d9', '#a78bfa', '#34d399', '#fb7185', '#fbbf24', '#60a5fa']

// The 3D canvas stays dark in both themes, as molecular viewers normally
// do: the pose colours above are chosen to separate against a dark field
// and would fall to about 2:1 on a light one. What changes is the hue --
// a neutral near-black rather than the saturated navy used before, which
// tinted every structure drawn on it.
const CANVAS = '#16181c'

function viewerBackground() {
  return CANVAS
}

// Residue labels sit on the canvas, not on a themed surface.
function labelColours() {
  return { fontColor: '#e9ecf0', backgroundColor: '#24282e' }
}

/**
 * Interactive 3D view of the pocket.
 *
 * Shows the receptor, any number of docked poses, the co-crystal ligand for
 * comparison, and the search box. The box is drawn because a pose touching
 * a box face is not a result -- Vina discards whatever protrudes, so the
 * conformation you are looking at may be a truncation rather than a
 * preference, and that is invisible without the box.
 */
export default function Viewer3D({
  receptorPath,
  poses = [],
  crystalPath,
  box,
  highlightResidues = [],
}) {
  const hostRef = useRef(null)
  const viewerRef = useRef(null)
  const [status, setStatus] = useState('idle')
  const [error, setError] = useState('')
  const [showBox, setShowBox] = useState(true)
  const [showCrystal, setShowCrystal] = useState(true)
  const [style, setStyle] = useState('cartoon')
  const [showSurface, setShowSurface] = useState(false)

  // Create the viewer once.
  useEffect(() => {
    if (!hostRef.current || viewerRef.current) return
    viewerRef.current = $3Dmol.createViewer(hostRef.current, {
      // A neutral canvas, following the app's theme. The old fixed value
      // was the same saturated navy as the rest of the interface, which
      // tinted every structure and left the overlay labels sitting on a
      // colour rather than on a surface.
      backgroundColor: viewerBackground(),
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
  }, [])

  useEffect(() => {
    const viewer = viewerRef.current
    if (!viewer || !receptorPath) return
    let cancelled = false

    async function draw() {
      setStatus('loading')
      setError('')
      try {
        // PDBQT is converted to PDB server-side. No browser viewer parses
        // AutoDock's format, and one served verbatim yields an empty model
        // that fails silently rather than raising.
        const receptorIsPdbqt = receptorPath.endsWith('.pdbqt')
        const receptorText = await api.fetchFile(
          receptorPath,
          receptorIsPdbqt ? 'pdb' : undefined,
        )
        if (cancelled) return

        viewer.clear()
        viewer.addModel(receptorText, 'pdb')

        if (style === 'cartoon') {
          viewer.setStyle({}, { cartoon: { color: '#243b5c', opacity: 0.95 } })
        } else if (style === 'line') {
          viewer.setStyle({}, { line: { colorscheme: 'grayCarbon', opacity: 0.5 } })
        } else {
          viewer.setStyle({}, { cartoon: { hidden: true } })
        }

        // Pocket residues as sticks, so contacts are visible rather than
        // buried inside the cartoon.
        if (highlightResidues.length) {
          const resi = highlightResidues
            .map((label) => parseInt(String(label).split(':').pop(), 10))
            .filter((n) => !Number.isNaN(n))
          if (resi.length) {
            viewer.addStyle(
              { resi },
              { stick: { radius: 0.14, colorscheme: 'cyanCarbon' } },
            )
            viewer.addResLabels(
              { resi },
              {
                font: 'IBM Plex Mono',
                fontSize: 10,
                ...labelColours(),
                backgroundOpacity: 0.8,
                showBackground: true,
              },
            )
          }
        }

        if (showSurface) {
          viewer.addSurface($3Dmol.SurfaceType.VDW, {
            opacity: 0.55,
            color: '#1d2b44',
          })
        }

        // Docked poses. Their model ids are kept so the camera can be
        // framed on the ligands rather than on the whole protein.
        const ligandModels = []
        for (const [index, pose] of poses.entries()) {
          const text = await api.fetchFile(pose.path, 'pdb')
          if (cancelled) return
          const model = viewer.addModel(text, 'pdb')
          model.setStyle(
            {},
            {
              stick: { radius: 0.18, color: POSE_COLOURS[index % POSE_COLOURS.length] },
            },
          )
          ligandModels.push(model.getID())
        }

        // Crystal ligand, drawn thinner and in a distinct warm colour so a
        // docked pose is never mistaken for the experimental one.
        if (showCrystal && crystalPath) {
          try {
            const crystalIsPdbqt = crystalPath.endsWith('.pdbqt')
            const text = await api.fetchFile(
              crystalPath,
              crystalIsPdbqt ? 'pdb' : undefined,
            )
            if (!cancelled) {
              const fmt = crystalPath.endsWith('.sdf') ? 'sdf' : 'pdb'
              const model = viewer.addModel(text, fmt)
              model.setStyle(
                {},
                { stick: { radius: 0.1, color: CRYSTAL_COLOUR, opacity: 0.95 } },
              )
              ligandModels.push(model.getID())
            }
          } catch {
            /* a run without a co-crystal ligand is normal */
          }
        }

        if (showBox && box && box.center_x !== undefined) {
          // Wireframe only. A translucent filled box looks better in a
          // still, but 3Dmol writes depth for transparent geometry, so the
          // front faces hide every ligand inside the box -- which is the
          // one thing the view exists to show, and it disappears without
          // any error.
          viewer.addBox({
            center: { x: box.center_x, y: box.center_y, z: box.center_z },
            dimensions: { w: box.size_x, h: box.size_y, d: box.size_z },
            color: '#4cc9d9',
            wireframe: true,
            linewidth: 1.5,
          })
        }

        // Frame the pocket, not the whole protein and not one ligand.
        //
        // Framing a single 12 Angstrom ligand fills the viewport with it,
        // so the 26 Angstrom search box runs off every edge and the pose
        // has no visible context; framing the whole protein buries the site
        // in a cartoon. Framing every ligand in the pocket and then pulling
        // back gives the box plus the fold around it.
        //
        // The camera is driven from model ids rather than from a coordinate
        // selection: 3Dmol's `within` takes an atom selection, and handing
        // it bare coordinates silently matches no atoms, which leaves the
        // view pointing at nothing.
        if (ligandModels.length) {
          viewer.zoomTo({ model: ligandModels })
          viewer.zoom(box && box.center_x !== undefined ? 0.45 : 0.8)
        } else {
          viewer.zoomTo()
        }
        viewer.render()
        setStatus('ready')
      } catch (exc) {
        if (!cancelled) {
          setError(String(exc.message || exc))
          setStatus('error')
        }
      }
    }

    draw()
    return () => {
      cancelled = true
    }
  }, [receptorPath, poses, crystalPath, box, showBox, showCrystal, style, showSurface, highlightResidues])

  const toggle = (active, label, onClick) => (
    <Button variant={active ? 'primary' : 'ghost'} onClick={onClick}>
      {label}
    </Button>
  )

  return (
    <div className="relative h-full min-h-[22rem] w-full overflow-hidden rounded-xl border border-line bg-[#16181c]">
      <div ref={hostRef} className="absolute inset-0" />

      {!receptorPath && (
        <div className="absolute inset-0">
          <Empty title="No structure loaded" icon="⬡">
            Run a screen, or open a previous run, to inspect its poses here.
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
          {toggle(style === 'cartoon', 'Cartoon', () =>
            setStyle(style === 'cartoon' ? 'hidden' : 'cartoon'),
          )}
          {toggle(showSurface, 'Surface', () => setShowSurface((v) => !v))}
          {box && toggle(showBox, 'Search box', () => setShowBox((v) => !v))}
          {crystalPath && toggle(showCrystal, 'Crystal ligand', () => setShowCrystal((v) => !v))}
        </div>
      )}

      {(poses.length > 0 || (crystalPath && showCrystal)) && (
        <div className="absolute right-3 top-3 space-y-1 rounded-xl border border-line bg-surface-1 px-3 py-2 backdrop-blur">
          {poses.map((pose, index) => (
            <LegendRow
              key={pose.path}
              colour={POSE_COLOURS[index % POSE_COLOURS.length]}
              label={pose.label}
            />
          ))}
          {crystalPath && showCrystal && (
            <LegendRow colour={CRYSTAL_COLOUR} label="crystal pose" dashed />
          )}
        </div>
      )}
    </div>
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
