import React, { useEffect, useState } from 'react'
import { api } from '../api.js'
import { Note, Spinner, Verdict, cx } from './ui.jsx'

/**
 * What is installed and what is not.
 *
 * Optional backends are genuinely optional here, so the panel says what
 * each one is for and what is lost without it rather than just marking it
 * red. A user who sees "MODELLER: missing" and nothing else cannot tell
 * whether their results are affected.
 */
export default function DoctorPanel() {
  const [state, setState] = useState({ status: 'loading' })

  useEffect(() => {
    api
      .doctor()
      .then((data) => setState({ status: 'ready', data }))
      .catch((error) => setState({ status: 'error', error: error.message }))
  }, [])

  if (state.status === 'loading') return <Spinner label="Checking backends" />
  if (state.status === 'error') return <Note tone="bad">{state.error}</Note>

  const { dependencies, ready, missing_required: missingRequired } = state.data
  const available = dependencies.filter((d) => d.available)
  const missing = dependencies.filter((d) => !d.available)

  return (
    <div className="space-y-4">
      {ready ? (
        <Note tone="info">
          Every required backend is present. Optional ones that are missing
          change what the pipeline can do, not whether it runs — each is listed
          below with what it would add.
        </Note>
      ) : (
        <Note tone="bad">
          Missing required: {missingRequired.join(', ')}. The pipeline cannot run
          until these are installed.
        </Note>
      )}

      <section>
        <h3 className="mb-2 text-2xs font-semibold uppercase tracking-wider text-ink-2">
          Available ({available.length})
        </h3>
        <div className="space-y-1">
          {available.map((dep) => (
            <div
              key={dep.key}
              className="flex items-center justify-between gap-3 rounded-lg border border-line bg-surface-2 px-3 py-1.5"
            >
              <span className="text-xs text-ink-1">{dep.name}</span>
              <span className="font-mono text-2xs text-ink-2">{dep.detail}</span>
            </div>
          ))}
        </div>
      </section>

      {missing.length > 0 && (
        <section>
          <h3 className="mb-2 text-2xs font-semibold uppercase tracking-wider text-ink-2">
            Missing ({missing.length})
          </h3>
          <div className="space-y-2">
            {missing.map((dep) => (
              <div
                key={dep.key}
                className={cx(
                  'rounded-lg border px-3 py-2',
                  dep.required
                    ? 'border-bad/40 bg-bad/5'
                    : 'border-line bg-surface-2',
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-medium text-ink-1">{dep.name}</span>
                  <Verdict value={dep.required ? 'fail' : 'warn'}>
                    {dep.required ? 'required' : 'optional'}
                  </Verdict>
                </div>
                {dep.purpose && (
                  <p className="mt-1 text-2xs leading-relaxed text-ink-2">
                    Used for: {dep.purpose}
                  </p>
                )}
                {dep.install && (
                  <code className="mt-1.5 block overflow-x-auto rounded bg-surface-2 px-2 py-1 font-mono text-2xs text-accent-strong">
                    {dep.install}
                  </code>
                )}
                {dep.note && (
                  <p className="mt-1 text-2xs leading-relaxed text-ink-2">{dep.note}</p>
                )}
              </div>
            ))}
          </div>
        </section>
      )}
    </div>
  )
}
