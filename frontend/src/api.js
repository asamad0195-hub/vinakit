// Thin wrapper over the Python API. Every call goes through one place so
// that an error from the server reaches the UI as a readable message rather
// than an unhandled rejection in the console.

const base = ''

async function request(path, options = {}) {
  const response = await fetch(base + path, {
    headers: options.body ? { 'content-type': 'application/json' } : undefined,
    ...options,
  })
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`
    try {
      const body = await response.json()
      if (body.detail) detail = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail)
    } catch {
      /* the body was not JSON; the status line is all we have */
    }
    throw new Error(detail)
  }
  return response.json()
}

export const api = {
  health: () => request('/api/health'),
  saveFile: (payload) =>
    request('/api/save', { method: 'POST', body: JSON.stringify(payload) }),
  reveal: (path) =>
    request('/api/reveal', { method: 'POST', body: JSON.stringify({ path }) }),
  doctor: () => request('/api/doctor'),
  updateStatus: (fetchRemote = true) =>
    request(`/api/update?fetch=${fetchRemote ? 'true' : 'false'}`),
  updateApply: () => request('/api/update', { method: 'POST' }),
  updateSettings: (payload) =>
    request('/api/update/settings', { method: 'POST', body: JSON.stringify(payload) }),

  workspace: () => request('/api/workspace'),
  setWorkspace: (payload) =>
    request('/api/workspace', { method: 'POST', body: JSON.stringify(payload) }),

  listJobs: () => request('/api/jobs'),
  job: (id, withLog = false) => request(`/api/jobs/${id}${withLog ? '?log=true' : ''}`),
  cancelJob: (id) => request(`/api/jobs/${id}/cancel`, { method: 'POST' }),

  startScreen: (payload) =>
    request('/api/runs/screen', { method: 'POST', body: JSON.stringify(payload) }),

  listRuns: () => request('/api/runs'),
  methods: (runId, caveat = true) =>
    request(
      `/api/runs/${encodeURIComponent(runId)}/methods?caveat=${caveat}`,
    ),
  results: (runId) => request(`/api/runs/${encodeURIComponent(runId)}/results`),
  poses: (runId) => request(`/api/runs/${encodeURIComponent(runId)}/poses`),
  interactions: (runId) => request(`/api/runs/${encodeURIComponent(runId)}/interactions`),
  structures: (runId) => request(`/api/runs/${encodeURIComponent(runId)}/structures`),
  admet: (runId) => request(`/api/runs/${encodeURIComponent(runId)}/admet`),
  variants: (runId) => request(`/api/runs/${encodeURIComponent(runId)}/variants`),
  checkVariants: (receptor, siteResidues) =>
    request('/api/variants', {
      method: 'POST',
      body: JSON.stringify({ receptor, site_residues: siteResidues || [] }),
    }),
  admetFor: (smiles) =>
    request('/api/admet', { method: 'POST', body: JSON.stringify({ smiles }) }),
  diagram: (runId, ligand, pose, includeVdw, options = {}) => {
    const { theme = 'dark', width, height, cutoff, kinds } = options
    // An empty or absent list means "no filter"; the server treats a list
    // it is given as authoritative, so sending one by accident would blank
    // the figure.
    const chosen = Array.isArray(kinds) && kinds.length ? kinds.join(',') : ''
    const extra =
      (width ? `&width=${Math.round(width)}` : '') +
      (height ? `&height=${Math.round(height)}` : '') +
      (cutoff ? `&cutoff=${cutoff}` : '') +
      (chosen ? `&kinds=${encodeURIComponent(chosen)}` : '')
    return request(
      `/api/runs/${encodeURIComponent(runId)}/diagram?ligand=${encodeURIComponent(ligand)}` +
        `&pose=${pose}&include_vdw=${includeVdw ? 'true' : 'false'}&theme=${theme}${extra}`,
    )
  },

  fileUrl: (path, format) =>
    `/api/file?path=${encodeURIComponent(path)}` + (format ? `&format=${format}` : ''),
  fetchFile: async (path, format) => {
    const response = await fetch(api.fileUrl(path, format))
    if (!response.ok) throw new Error(`could not read ${path}`)
    return response.text()
  },

  upload: async (file) => {
    const form = new FormData()
    form.append('file', file)
    const response = await fetch('/api/upload', { method: 'POST', body: form })
    if (!response.ok) {
      let detail = 'upload failed'
      try {
        const body = await response.json()
        if (body.detail) detail = body.detail
      } catch {
        /* not JSON */
      }
      throw new Error(detail)
    }
    return response.json()
  },

  // Fetch a PDB entry and describe it, before committing to a run.
  renderComposite: (runId, payload) =>
    request(`/api/runs/${encodeURIComponent(runId)}/composite`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  resolvePubchem: (queries) =>
    request('/api/pubchem/resolve', {
      method: 'POST',
      body: JSON.stringify({ queries }),
    }),

  sitePreview: (payload) =>
    request('/api/site/preview', { method: 'POST', body: JSON.stringify(payload) }),

  fetchStructure: (pdbId) =>
    request('/api/structure/fetch', {
      method: 'POST',
      body: JSON.stringify({ pdb_id: pdbId }),
    }),

  // The same description for a structure already on disk.
  describeStructure: (path) =>
    request('/api/structure/fetch', {
      method: 'POST',
      body: JSON.stringify({ path }),
    }),

  // Publication figures.
  // What a finished run wrote to its own log file, for the Progress page
  // to show once the job that produced it is long over.
  runLog: (runId) => request(`/api/runs/${encodeURIComponent(runId)}/log`),

  figureCatalogue: (runId) =>
    request(`/api/runs/${encodeURIComponent(runId)}/figures`),
  renderFigures: (runId, payload) =>
    request(`/api/runs/${encodeURIComponent(runId)}/figures`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  figureUrl: (path) => `/api/figure?path=${encodeURIComponent(path)}`,

  // SYBYL mol2 conversion.
  convertible: (runId) =>
    request(`/api/runs/${encodeURIComponent(runId)}/convertible`),
  convertMol2: (payload) =>
    request('/api/convert/mol2', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
}

// Subscribe to a job's progress. Returns an unsubscribe function.
export function watchJob(id, onUpdate, onEnd) {
  const source = new EventSource(`/api/jobs/${id}/stream`)
  source.onmessage = (event) => {
    const snapshot = JSON.parse(event.data)
    onUpdate(snapshot)
    if (['succeeded', 'failed', 'cancelled'].includes(snapshot.status)) {
      source.close()
      onEnd?.(snapshot)
    }
  }
  source.onerror = () => source.close()
  return () => source.close()
}
