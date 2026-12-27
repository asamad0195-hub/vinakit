// Building a 3Dmol scene, once, for two different destinations.
//
// The on-screen viewer and the figure exporter must show the same thing --
// a figure that does not match what you were looking at is worse than no
// export at all. So the scene is described by a plain object and drawn by
// one function, which the live canvas and an offscreen canvas both call.
// The only difference between them is pixel size and background.

import * as $3Dmol from '3dmol'
import { api } from './api.js'

export const POSE_COLOURS = [
  '#4cc9d9', '#a78bfa', '#34d399', '#fb7185', '#fbbf24', '#60a5fa',
]
export const CRYSTAL_COLOUR = '#f5b547'

// Above this many lining residues, labelling every one obscures the thing
// being labelled, so the labels are dropped and the sticks carry the
// information on their own.
const LABEL_LIMIT = 16
const MAX_LABELS = 12

/** Canvas backgrounds. "paper" is what a journal wants; "dark" reads better on screen. */
export const BACKGROUNDS = {
  dark: {
    colour: '#16181c',
    label: 'Dark',
    labelInk: '#e9ecf0',
    labelBg: '#24282e',
    outline: '#05070a',
  },
  paper: {
    colour: '#ffffff',
    label: 'White',
    labelInk: '#16181c',
    labelBg: '#eef1f5',
    outline: '#000000',
  },
  transparent: {
    colour: '#ffffff',
    label: 'Transparent',
    labelInk: '#16181c',
    labelBg: '#eef1f5',
    outline: '#000000',
  },
}

/** Cartoon colouring. Solid is the only one that uses `colour`. */
export const CARTOON_SCHEMES = [
  ['solid', 'One colour'],
  ['spectrum', 'Rainbow N→C'],
  ['chain', 'By chain'],
  ['ssPyMOL', 'By secondary structure'],
]

export const DEFAULT_STYLE = {
  representation: 'cartoon', // cartoon | line | hidden
  cartoonScheme: 'solid',
  cartoonColour: '#4a6c9b',
  cartoonOpacity: 0.95,
  surface: false,
  surfaceColour: '#8fa6c4',
  surfaceOpacity: 0.55,
  poseColours: [...POSE_COLOURS],
  crystalColour: CRYSTAL_COLOUR,
  boxColour: '#4cc9d9',
  background: 'dark',
  showBox: true,
  showCrystal: true,
  showContacts: true,
  contactScheme: 'cyanCarbon',
  labelResidues: true,
  showInteractions: true,
  labelDistances: true,
  interactionWidth: 0.12,
  // 'type' takes each line's colour from the interaction it shows, which
  // is what keeps the 3D view and the 2D map readable against each other.
  // 'one' paints them all the same, for a figure where the lines are meant
  // to read as one annotation rather than as a classification.
  interactionColourMode: 'type',
  interactionColour: '#67e8f9',
  interactionColours: {},
  outline: true,
  outlineWidth: 0.08,
  cartoonThickness: 0.4,
}

// Structure text is fetched once per path and kept, so that changing a
// colour does not re-download a 10 MB receptor, and so the exporter draws
// from exactly the same bytes as the screen.
const textCache = new Map()

export async function structureText(path, as) {
  const key = `${path}|${as || ''}`
  if (!textCache.has(key)) textCache.set(key, api.fetchFile(path, as))
  return textCache.get(key)
}

function cartoonSpec(style) {
  // thickness stands in for PyMOL's cartoon_loop_radius. The default ribbon
  // is thin enough that a loop nearly vanishes once a figure is scaled to a
  // column width; PyMOL figure recipes raise it for the same reason.
  const base = { opacity: style.cartoonOpacity, thickness: style.cartoonThickness }
  switch (style.cartoonScheme) {
    case 'spectrum':
      return { ...base, color: 'spectrum' }
    case 'chain':
      return { ...base, colorscheme: 'chain' }
    case 'ssPyMOL':
      return { ...base, colorscheme: 'ssPyMOL' }
    default:
      return { ...base, color: style.cartoonColour }
  }
}

/**
 * Draw a scene into a viewer.
 *
 * Returns the ids of the ligand models so the caller can frame the camera
 * on them. Never calls render(): the caller decides when, because the
 * exporter needs to set the camera first.
 */
export async function drawScene(viewer, scene, style, { isCancelled = () => false } = {}) {
  const {
    receptorPath,
    poses = [],
    crystalPath,
    box,
    highlightResidues = [],
    interactionLines = [],
  } = scene
  const palette = BACKGROUNDS[style.background] || BACKGROUNDS.dark

  viewer.clear()
  viewer.setBackgroundColor(
    palette.colour,
    style.background === 'transparent' ? 0 : 1,
  )

  // An outline around every shape. This is what PyMOL's ray_trace_mode 1
  // does, and it is most of why a PyMOL figure reads clearly at print size:
  // edges stay legible when the image is scaled down and shading alone
  // stops separating one helix from the one behind it.
  if (style.outline) {
    viewer.setViewStyle({
      style: 'outline',
      color: palette.outline,
      width: style.outlineWidth,
    })
  } else {
    viewer.setViewStyle({})
  }

  if (receptorPath) {
    // PDBQT is converted server-side: no browser viewer parses AutoDock's
    // format, and one served verbatim yields an empty model that fails
    // silently rather than raising.
    const text = await structureText(
      receptorPath,
      receptorPath.endsWith('.pdbqt') ? 'pdb' : undefined,
    )
    if (isCancelled()) return []
    viewer.addModel(text, 'pdb')

    if (style.representation === 'cartoon') {
      viewer.setStyle({}, { cartoon: cartoonSpec(style) })
    } else if (style.representation === 'line') {
      viewer.setStyle({}, { line: { colorscheme: 'grayCarbon', opacity: 0.5 } })
    } else {
      viewer.setStyle({}, { cartoon: { hidden: true } })
    }

    // Contact residues as sticks, so what the ligand touches is visible
    // rather than buried inside the cartoon.
    //
    // Selected per chain. A selection of bare residue numbers picks that
    // number out of *every* chain, so in a dimer the contacts of one copy
    // lit up the equivalent residues of the other as well.
    const byChain = new Map()
    for (const label of highlightResidues) {
      const text = String(label)
      const [chain, number] = text.includes(':')
        ? [text.slice(0, text.indexOf(':')), text.slice(text.indexOf(':') + 1)]
        : ['', text]
      const resi = parseInt(number, 10)
      if (Number.isNaN(resi)) continue
      if (!byChain.has(chain)) byChain.set(chain, [])
      byChain.get(chain).push(resi)
    }
    const contactCount = [...byChain.values()].reduce((n, list) => n + list.length, 0)

    if (style.showContacts && contactCount) {
      for (const [chain, resi] of byChain) {
        const selection = chain ? { chain, resi } : { resi }
        viewer.addStyle(selection, {
          stick: { radius: 0.14, colorscheme: style.contactScheme || 'cyanCarbon' },
        })
        // Labels are capped. A pocket lined by forty residues drawn with
        // forty labels is a grey mass with the structure hidden behind it,
        // which is worse than no labels: the sticks still show where the
        // contacts are.
        if (style.labelResidues && contactCount <= LABEL_LIMIT) {
          const labelled = resi.slice(0, MAX_LABELS)
          viewer.addResLabels(
            chain ? { chain, resi: labelled } : { resi: labelled },
            {
              font: 'IBM Plex Mono',
              fontSize: 10,
              fontColor: palette.labelInk,
              backgroundColor: palette.labelBg,
              backgroundOpacity: 0.8,
              showBackground: true,
            },
          )
        }
      }
    }

    // One dashed line per detected interaction, between the atom pair
    // the measurement was taken on, in the colour the 2D map draws that
    // type. This is the equivalent of a PyMOL distance object: the point
    // of it is that the line is measured rather than decorative, so the
    // distance is on it.
    if (style.showInteractions && interactionLines.length) {
      for (const line of interactionLines) {
        const from = line.ligand
        const to = line.receptor
        if (!Array.isArray(from) || !Array.isArray(to)) continue
        const start = { x: from[0], y: from[1], z: from[2] }
        const end = { x: to[0], y: to[1], z: to[2] }
        const colour =
          style.interactionColourMode === 'one'
            ? style.interactionColour || '#67e8f9'
            : (style.interactionColours || {})[line.kind] || line.colour || '#94a3b8'
        viewer.addCylinder({
          start,
          end,
          radius: style.interactionWidth || 0.12,
          color: colour,
          dashed: true,
          dashLength: 0.28,
          gapLength: 0.2,
          fromCap: 1,
          toCap: 1,
        })
        if (style.labelDistances && interactionLines.length <= LABEL_LIMIT) {
          viewer.addLabel(`${line.distance}`, {
            position: {
              x: (start.x + end.x) / 2,
              y: (start.y + end.y) / 2,
              z: (start.z + end.z) / 2,
            },
            font: 'IBM Plex Mono',
            fontSize: 8,
            fontColor: colour || palette.labelInk,
            backgroundColor: palette.labelBg,
            backgroundOpacity: 0.4,
            showBackground: true,
            alignment: 'center',
          })
        }
      }
    }

    if (style.surface) {
      viewer.addSurface($3Dmol.SurfaceType.VDW, {
        opacity: style.surfaceOpacity,
        color: style.surfaceColour,
      })
    }
  }

  const ligandModels = []
  for (const [index, pose] of poses.entries()) {
    const text = await structureText(pose.path, 'pdb')
    if (isCancelled()) return ligandModels
    const model = viewer.addModel(text, 'pdb')
    model.setStyle(
      {},
      {
        stick: {
          radius: 0.18,
          color: style.poseColours[index % style.poseColours.length],
        },
      },
    )
    ligandModels.push(model.getID())
  }

  // Crystal ligand, thinner and in a distinct warm colour so a docked pose
  // is never mistaken for the experimental one.
  if (style.showCrystal && crystalPath) {
    try {
      const text = await structureText(
        crystalPath,
        crystalPath.endsWith('.pdbqt') ? 'pdb' : undefined,
      )
      if (!isCancelled()) {
        const model = viewer.addModel(text, crystalPath.endsWith('.sdf') ? 'sdf' : 'pdb')
        model.setStyle({}, { stick: { radius: 0.1, color: style.crystalColour, opacity: 0.95 } })
        ligandModels.push(model.getID())
      }
    } catch {
      /* a run without a co-crystal ligand is normal */
    }
  }

  if (style.showBox && box && box.center_x !== undefined) {
    // Wireframe only. A translucent filled box looks better in a still,
    // but 3Dmol writes depth for transparent geometry, so the front faces
    // hide every ligand inside the box -- the one thing the view exists to
    // show -- and it disappears without any error.
    viewer.addBox({
      center: { x: box.center_x, y: box.center_y, z: box.center_z },
      dimensions: { w: box.size_x, h: box.size_y, d: box.size_z },
      color: style.boxColour,
      wireframe: true,
      linewidth: 1.5,
    })
  }

  return ligandModels
}

/**
 * Frame the pocket -- not the whole protein, and not one ligand.
 *
 * Framing a single 12 A ligand fills the viewport with it, so a 26 A
 * search box runs off every edge; framing the whole protein buries the
 * site in a cartoon. Framing every ligand and pulling back gives the box
 * plus the fold around it. The camera is driven from model ids because
 * 3Dmol's `within` takes an atom selection, and bare coordinates silently
 * match no atoms, leaving the view pointing at nothing.
 */
export function frameScene(viewer, ligandModels, box, highlightResidues = []) {
  if (ligandModels.length) {
    viewer.zoomTo({ model: ligandModels })
    viewer.zoom(box && box.center_x !== undefined ? 0.45 : 0.8)
    return
  }
  // No poses yet -- this is the site-preview case. Framing the whole
  // protein leaves the box a few pixels across in a corner, which is
  // exactly the thing the preview exists to show, so frame the residues
  // the box encloses instead and pull back enough to keep the fold around
  // them for orientation.
  const resi = highlightResidues
    .map((label) => parseInt(String(label).split(':').pop(), 10))
    .filter((n) => !Number.isNaN(n))
  if (resi.length) {
    viewer.zoomTo({ resi })
    viewer.zoom(0.6)
  } else {
    viewer.zoomTo()
  }
}

/**
 * Render the same scene offscreen at a publication size and return a PNG.
 *
 * The on-screen canvas is whatever size the window happens to be, which is
 * never 300 dpi at 89 mm. WebGL will not rasterise a detached canvas, so
 * the offscreen host is attached but positioned out of view.
 */
export async function renderToPng(scene, style, { widthPx, heightPx, view, zoom }) {
  const host = document.createElement('div')
  host.style.cssText = `position:fixed;left:-20000px;top:0;width:${widthPx}px;height:${heightPx}px;`
  document.body.appendChild(host)
  try {
    const viewer = $3Dmol.createViewer(host, {
      backgroundColor: (BACKGROUNDS[style.background] || BACKGROUNDS.dark).colour,
      antialias: true,
      // A still has no interaction to stay smooth for, so ask for the
      // better buffer; without this the export is visibly aliased next to
      // the on-screen view.
      preserveDrawingBuffer: true,
    })
    const ligandModels = await drawScene(viewer, scene, style)
    if (view) viewer.setView(view)
    else frameScene(viewer, ligandModels, scene.box, scene.highlightResidues)
    // A figure panel wants the pocket, not the whole fold: the on-screen
    // framing deliberately pulls back to show the box, which at panel size
    // leaves the ligand a few pixels across.
    if (zoom) viewer.zoom(zoom)
    viewer.render()
    return viewer.pngURI()
  } finally {
    host.remove()
  }
}
