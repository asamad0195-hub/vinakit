// The grid box a site choice would produce, computed while you choose it.
//
// Picking a site used to be a form submitted into the dark: you typed
// coordinates or residue numbers, started a run, and found out twenty
// minutes later whether the box had landed on the pocket. The server can
// answer that in milliseconds, so it is asked on every edit and the answer
// is drawn over the structure.

import { useEffect, useRef, useState } from 'react'
import { api } from './api.js'

const DEBOUNCE_MS = 350

function requestFor(path, site) {
  if (!path || !site) return null
  if (site.mode === 'ligand') {
    return site.ligand ? { path, mode: 'ligand', ligand: site.ligand } : null
  }
  if (site.mode === 'residues') {
    return site.residues?.trim() ? { path, mode: 'residues', residues: site.residues } : null
  }
  if (site.mode === 'blind') return { path, mode: 'blind' }
  if (site.mode === 'box') {
    const centre = (site.center || []).map(Number)
    const size = (site.size || []).map(Number)
    const complete = (a) => a.length === 3 && a.every((v) => Number.isFinite(v))
    if (!complete(centre) || !complete(size)) return null
    return {
      path,
      mode: 'box',
      center: { x: centre[0], y: centre[1], z: centre[2] },
      size: { x: size[0], y: size[1], z: size[2] },
    }
  }
  return null
}

export default function useSitePreview(path, site) {
  const [preview, setPreview] = useState(null)
  const [pending, setPending] = useState(false)
  // Guards against an older, slower request overwriting a newer answer --
  // easy to trigger by typing, since a blind box takes longer than a
  // residue one.
  const ticket = useRef(0)

  const body = requestFor(path, site)
  const key = body ? JSON.stringify(body) : ''

  useEffect(() => {
    if (!key) {
      setPreview(null)
      setPending(false)
      return undefined
    }
    const mine = ++ticket.current
    setPending(true)
    const timer = setTimeout(() => {
      api
        .sitePreview(JSON.parse(key))
        .then((data) => {
          if (ticket.current === mine) setPreview(data)
        })
        .catch((error) => {
          if (ticket.current === mine) setPreview({ ok: false, error: error.message })
        })
        .finally(() => {
          if (ticket.current === mine) setPending(false)
        })
    }, DEBOUNCE_MS)
    return () => clearTimeout(timer)
  }, [key])

  return { preview, pending }
}
