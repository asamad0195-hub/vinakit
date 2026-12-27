// Handing a file to the user.
//
// `<a download>` cannot be used in this app. pywebview drives WKWebView on
// macOS, which ignores the download attribute and navigates to the URL
// instead -- and a native window has no address bar and no back button, so
// the user ends up looking at a bare SVG with no way back. Everything here
// exists to make sure the page never navigates.
//
// Exports are written by the server into the results folder and the page is
// told where they went. They used to go through a native save dialog every
// time, which is modal: the request did not come back until someone answered
// a dialog the page never mentioned, so an export read as a dead button.
// `saveAs` still offers the dialog for when somewhere else is wanted.

import { api } from './api.js'

let desktopMode = null

/** Whether the app is running inside the native window. */
export async function isDesktop() {
  if (desktopMode === null) {
    try {
      desktopMode = Boolean((await api.health()).desktop)
    } catch {
      desktopMode = false
    }
  }
  return desktopMode
}

// A browser download, via an object URL that is revoked once the click has
// been dispatched. Revoking it synchronously races the download in Safari.
function browserDownload(blob, filename) {
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename
  anchor.rel = 'noopener'
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  setTimeout(() => URL.revokeObjectURL(url), 10_000)
}

function describe(result) {
  if (!result || !result.supported) return null
  if (result.cancelled) return { ok: false, cancelled: true }
  return { ok: true, path: result.saved, revealable: Boolean(result.can_reveal) }
}

/**
 * Save text the page already holds -- a CSV, an SVG built in the browser.
 *
 * Returns where it went, so the caller can show the path and offer to open
 * the folder. `ask` raises the native save dialog instead.
 */
export async function saveText(text, filename, mime = 'text/plain', ask = false) {
  try {
    const outcome = describe(
      await api.saveFile({ content: text, name: filename, ask }),
    )
    if (outcome) return outcome
  } catch (error) {
    if (ask) throw error
    // Fall through to a browser download rather than losing the export.
  }
  browserDownload(new Blob([text], { type: mime }), filename)
  return { ok: true, path: null }
}

/**
 * Save a file that is already on disk in the workspace.
 *
 * The figures and mol2 files are written server-side before the page ever
 * sees them, so this copies rather than re-encoding anything.
 */
export async function saveServerFile(path, filename, ask = false) {
  try {
    const outcome = describe(await api.saveFile({ path, name: filename, ask }))
    if (outcome) return outcome
  } catch (error) {
    if (ask) throw error
  }
  const response = await fetch(`/api/file?path=${encodeURIComponent(path)}`)
  if (!response.ok) throw new Error(`could not read ${filename}`)
  browserDownload(await response.blob(), filename)
  return { ok: true, path: null }
}

/** Save a data URL -- what a canvas render gives back. */
export async function saveDataUrl(dataUrl, filename, ask = false) {
  const response = await fetch(dataUrl)
  const blob = await response.blob()
  try {
    const buffer = await blob.arrayBuffer()
    const outcome = describe(
      await api.saveFile({
        name: filename,
        content: btoa(
          Array.from(new Uint8Array(buffer), (b) => String.fromCharCode(b)).join(''),
        ),
        base64: true,
        ask,
      }),
    )
    if (outcome) return outcome
  } catch (error) {
    if (ask) throw error
  }
  browserDownload(blob, filename)
  return { ok: true, path: null }
}

/** Show a written file in Finder/Explorer. Quietly does nothing in a browser. */
export async function reveal(path) {
  try {
    if (await isDesktop()) await api.reveal(path)
  } catch {
    /* revealing is a convenience; failing at it must not break the page */
  }
}
