import React, { useEffect, useState } from 'react'
import { api } from '../api.js'
import { Button, Empty, Note, Spinner } from './ui.jsx'
import { saveText } from '../save.js'

/**
 * The schematic 2D interaction diagram.
 *
 * The caption the server returns travels with the figure rather than being
 * dropped: it states that the layout carries no geometric meaning, and, if
 * the receptor was read without chemical perception, that whole classes of
 * interaction are missing from the picture rather than absent from the pose.
 * A clean-looking diagram with no caption would imply a complete one.
 */
export default function Diagram2D({ runId, ligand, pose = 1 }) {
  const [state, setState] = useState({ status: 'idle' })
  const [includeVdw, setIncludeVdw] = useState(false)
  const [saved, setSaved] = useState('')

  useEffect(() => {
    if (!runId || !ligand) {
      setState({ status: 'idle' })
      return
    }
    let cancelled = false
    setState({ status: 'loading' })
    api
      .diagram(runId, ligand, pose, includeVdw)
      .then((data) => !cancelled && setState({ status: 'ready', data }))
      .catch((error) => !cancelled && setState({ status: 'error', error: error.message }))
    return () => {
      cancelled = true
    }
  }, [runId, ligand, pose, includeVdw])

  if (state.status === 'idle') {
    return (
      <Empty title="No pose selected" icon="◇">
        Choose a compound to see its contacts drawn in 2D.
      </Empty>
    )
  }
  if (state.status === 'loading') {
    return (
      <div className="flex h-full items-center justify-center">
        <Spinner label="Drawing interactions" />
      </div>
    )
  }
  if (state.status === 'error') {
    return (
      <Empty title="No diagram for this pose" icon="◇">
        {state.error}
      </Empty>
    )
  }

  const { data } = state

  async function download() {
    const name = `${ligand}-pose${pose}-interactions.svg`
    try {
      const result = await saveText(data.svg, name, 'image/svg+xml')
      setSaved(result.cancelled ? '' : result.path || name)
    } catch (exc) {
      setSaved('')
      console.error(exc)
    }
  }

  return (
    <div className="flex h-full min-h-0 flex-col gap-3">
      <div className="flex items-center justify-between gap-2">
        <Button
          variant={includeVdw ? 'primary' : 'ghost'}
          onClick={() => setIncludeVdw((v) => !v)}
        >
          van der Waals contacts
        </Button>
        <Button onClick={download}>Export SVG</Button>
      </div>

      <div className="min-h-0 flex-1 overflow-auto rounded-xl border border-line bg-surface-2 p-2">
        {data.ok ? (
          <div
            className="[&>svg]:h-auto [&>svg]:w-full"
            dangerouslySetInnerHTML={{ __html: data.svg }}
          />
        ) : (
          <Empty title="Could not draw this pose">{data.error}</Empty>
        )}
      </div>

      {data.caption && <Note tone="info">{data.caption}</Note>}
    </div>
  )
}
