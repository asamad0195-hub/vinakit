import React, { useEffect, useRef, useState } from 'react'
import { Button, Empty, Verdict, cx } from './ui.jsx'

/**
 * Live view of a running pipeline.
 *
 * Decisions and validation checks are lifted out of the log rather than
 * left in it. The pipeline's whole design is that nothing consequential
 * happens silently, which only holds if the user can actually see those
 * lines: buried in four hundred lines of output, a DECISION is as good as
 * hidden.
 */
export default function JobConsole({ job, onCancel }) {
  const [tab, setTab] = useState('decisions')
  const logRef = useRef(null)
  const [pinned, setPinned] = useState(true)

  useEffect(() => {
    if (pinned && logRef.current) {
      logRef.current.scrollTop = logRef.current.scrollHeight
    }
  }, [job?.log, job?.n_log_lines, pinned, tab])

  if (!job) {
    return (
      <Empty title="No run yet" icon="▸">
        Start a run to watch the pipeline work. Every automatic choice it makes
        is reported here as it happens.
      </Empty>
    )
  }

  const running = job.status === 'running' || job.status === 'queued'
  const checks = job.checks || []
  const failures = checks.filter((c) => c.verdict === 'FAIL')
  const warnings = checks.filter((c) => c.verdict === 'WARN')

  const tabs = [
    ['decisions', `Decisions ${job.decisions?.length ? `(${job.decisions.length})` : ''}`],
    ['checks', `Checks ${checks.length ? `(${checks.length})` : ''}`],
    ['log', 'Full log'],
  ]

  return (
    <div className="flex h-full min-h-0 flex-col gap-3">
      <div className="rounded-xl border border-ink-600/70 bg-ink-800/40 p-3">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <StatusDot status={job.status} />
              <span className="text-sm font-semibold text-slate-100">{job.label}</span>
              <span className="text-2xs text-slate-500">{job.kind}</span>
            </div>
            <p className="mt-0.5 tnum text-2xs text-slate-500">
              {Math.round(job.elapsed)}s elapsed
              {job.stage && ` · ${job.stage}`}
            </p>
          </div>
          {running && (
            <Button variant="danger" onClick={() => onCancel?.(job.id)}>
              Stop
            </Button>
          )}
        </div>

        {job.progress && (
          <div className="mt-3">
            <div className="mb-1 flex justify-between text-2xs text-slate-400">
              <span>{job.progress.label}</span>
              <span className="tnum">
                {job.progress.done}/{job.progress.total}
              </span>
            </div>
            <div className="h-1.5 overflow-hidden rounded-full bg-ink-700">
              <div
                className="h-full rounded-full bg-accent transition-[width] duration-500"
                style={{ width: `${job.progress.percent}%` }}
              />
            </div>
          </div>
        )}

        {job.status === 'failed' && job.error && (
          <p className="mt-3 rounded-lg border border-bad/30 bg-bad/5 px-3 py-2 text-2xs leading-relaxed text-bad">
            {job.error}
          </p>
        )}

        {(failures.length > 0 || warnings.length > 0) && (
          <div className="mt-3 flex gap-2">
            {failures.length > 0 && <Verdict value="FAIL">{failures.length} failed</Verdict>}
            {warnings.length > 0 && <Verdict value="WARN">{warnings.length} warnings</Verdict>}
          </div>
        )}
      </div>

      <div className="flex gap-1 border-b border-ink-600/60">
        {tabs.map(([key, label]) => (
          <button
            key={key}
            type="button"
            onClick={() => setTab(key)}
            className={cx(
              '-mb-px border-b-2 px-3 py-1.5 text-2xs font-medium transition-colors',
              tab === key
                ? 'border-accent text-accent-soft'
                : 'border-transparent text-slate-500 hover:text-slate-300',
            )}
          >
            {label}
          </button>
        ))}
      </div>

      <div className="min-h-0 flex-1 overflow-auto" ref={tab === 'log' ? logRef : null}>
        {tab === 'decisions' && (
          <ul className="space-y-1.5">
            {(job.decisions || []).map((decision, index) => (
              <li
                key={index}
                className="rounded-lg border border-ink-600/60 bg-ink-900/40 px-3 py-2 text-2xs leading-relaxed text-slate-300"
              >
                {decision}
              </li>
            ))}
            {!job.decisions?.length && (
              <p className="px-1 py-4 text-2xs text-slate-500">
                No automatic choices recorded yet.
              </p>
            )}
          </ul>
        )}

        {tab === 'checks' && (
          <ul className="space-y-1.5">
            {checks.map((check, index) => (
              <li
                key={index}
                className="flex items-start gap-2 rounded-lg border border-ink-600/60 bg-ink-900/40 px-3 py-2"
              >
                <Verdict value={check.verdict} />
                <span className="text-2xs leading-relaxed text-slate-300">{check.text}</span>
              </li>
            ))}
            {!checks.length && (
              <p className="px-1 py-4 text-2xs text-slate-500">No checks reported yet.</p>
            )}
          </ul>
        )}

        {tab === 'log' && (
          <pre className="whitespace-pre-wrap break-words font-mono text-2xs leading-relaxed text-slate-400">
            {(job.log || []).join('\n') || 'Waiting for output…'}
          </pre>
        )}
      </div>

      {tab === 'log' && (
        <label className="flex items-center gap-2 text-2xs text-slate-500">
          <input
            type="checkbox"
            checked={pinned}
            onChange={(e) => setPinned(e.target.checked)}
            className="accent-accent"
          />
          Follow output
        </label>
      )}
    </div>
  )
}

function StatusDot({ status }) {
  const map = {
    running: 'bg-accent animate-pulse',
    queued: 'bg-slate-500',
    succeeded: 'bg-good',
    failed: 'bg-bad',
    cancelled: 'bg-warn',
  }
  return <span className={cx('h-2 w-2 shrink-0 rounded-full', map[status] || 'bg-slate-500')} />
}
