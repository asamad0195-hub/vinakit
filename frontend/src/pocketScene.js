// The scene a pocket figure is drawn from.
//
// Assembling it needs the same three answers the Results page works out --
// which receptor file carries the right numbering, which pose is the one
// worth printing, and which residues it touches -- so it is written once
// here and used by both.

import { api } from './api.js'

// The analysis copy carries explicit hydrogens and correct numbering,
// which is what the residue labels refer to.
const RECEPTOR_PREFERENCE = [
  'receptor_for_analysis_ordered.pdb',
  'receptor_clean.pdb',
  'receptor.pdbqt',
]

export function pickReceptor(structures) {
  const files = structures?.receptor || []
  for (const name of RECEPTOR_PREFERENCE) {
    const found = files.find((f) => f.name === name)
    if (found) return found.path
  }
  return files[0]?.path || null
}

/**
 * The best-scoring ligand's top pose, with the residues it contacts.
 *
 * A pocket figure shows one pose, not thirty-six: the one the run is
 * about. Which that is comes from the results table rather than from the
 * file listing, because the file listing is in alphabetical order and
 * would put aspirin at the top of an EGFR screen.
 */
export async function bestPoseScene(runId) {
  const [structures, results] = await Promise.all([
    api.structures(runId),
    api.results(runId),
  ])

  const receptorPath = pickReceptor(structures)
  const rows = results?.rows || []
  if (!receptorPath || rows.length === 0) {
    return { receptorPath, poses: [], box: structures?.box, label: '' }
  }

  const best = [...rows].sort(
    (a, b) => Number(a.affinity_kcal_mol) - Number(b.affinity_kcal_mol),
  )[0]
  const label = best.ligand || best.compound || ''

  // Pose files use a filesystem-safe spelling of the ligand name, so the
  // two are compared with punctuation and the "2of2" protomer suffix
  // folded away rather than matched literally.
  const key = normalise(label)
  const pose = (structures?.poses || []).find(
    (f) => normalise(f.name).startsWith(`${key}outpose1`),
  )

  // Contact residues come from the diagram endpoint rather than from the
  // interaction matrix: the matrix is served as the CSV it is on disk,
  // caveat comment lines and all, while the diagram has already resolved
  // which residues this particular pose touches.
  let contacts = []
  try {
    const diagram = await api.diagram(runId, label, 1, false, { width: 400, height: 300 })
    contacts = diagram?.residues || []
  } catch {
    /* a run without interaction analysis still gives a usable pocket view */
  }

  return {
    receptorPath,
    poses: pose ? [{ path: pose.path, label }] : [],
    crystalPath: structures?.crystal_ligand?.path,
    box: structures?.box,
    highlightResidues: contacts,
    label,
    affinity: Number(best.affinity_kcal_mol),
  }
}

function normalise(name) {
  return String(name)
    .toLowerCase()
    .replace(/\.(pdbqt|pdb|sdf|mol2)$/, '')
    .replace(/(\d+)\s*of\s*(\d+)/g, '$1$2')
    .replace(/[^a-z0-9]/g, '')
}
