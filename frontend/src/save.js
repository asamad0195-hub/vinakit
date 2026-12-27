// Handing a file to the user.
//
// `<a download>` cannot be used in this app. pywebview drives WKWebView on
// macOS, which ignores the download attribute and navigates to the URL
// instead -- and a native window has no address bar and no back button, so
// the user ends up looking at a bare SVG with no way back. Everything here
// exists to make sure the page never navigates.
//
// In the window, the server shows a native save dialog (it runs in the same
// process as the window, so it can). In a browser there is no such dialog
// and an object-URL download is both correct and expected, so that is the
// fallback -- the same code path works in `vinakit app --browser` and in
// the Vite dev server.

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

/**
 * Save text the page already holds -- a CSV, an SVG built in the browser.
 *
 * Returns a short status the caller can show: where it went, or that the
 * user cancelled.
 */
export async function saveText(text, filename, mime = 'text/plain') {
  if (await isDesktop()) {
    const result = await api.saveFile({ content: text, name: filename })
    if (result.supported) {
      return result.saved
        ? { ok: true, path: result.saved }
        : { ok: false, cancelled: true }
    }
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
export async function saveServerFile(path, filename) {
  if (await isDesktop()) {
    const result = await api.saveFile({ path, name: filename })
    if (result.supported) {
      return result.saved
        ? { ok: true, path: result.saved }
        : { ok: false, cancelled: true }
    }
  }
  const response = await fetch(`/api/file?path=${encodeURIComponent(path)}`)
  if (!response.ok) throw new Error(`could not read ${filename}`)
  browserDownload(await response.blob(), filename)
  return { ok: true, path: null }
}

/** Save a data URL -- what a canvas render gives back. */
export async function saveDataUrl(dataUrl, filename) {
  const response = await fetch(dataUrl)
  const blob = await response.blob()
  if (await isDesktop()) {
    // Round-tripping megabytes of base64 through JSON is wasteful, so the
    // bytes go to a temporary file first and the dialog copies from there.
    const buffer = await blob.arrayBuffer()
    const result = await api.saveFile({
      name: filename,
      content: btoa(
        Array.from(new Uint8Array(buffer), (b) => String.fromCharCode(b)).join(''),
      ),
      base64: true,
    })
    if (result.supported) {
      return result.saved
        ? { ok: true, path: result.saved }
        : { ok: false, cancelled: true }
    }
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
