import { useCallback, useEffect, useState } from 'react'
import { api } from '../api.js'
import { Button, Checkbox, Note, Panel, Spinner } from './ui.jsx'

// What this installation is, against what the remote has.
//
// The first read does not fetch: opening the Environment page should not
// wait on the network, and the server has usually already checked at launch.
// "Check now" is what goes out to the remote.

export default function UpdatePanel() {
  const [state, setState] = useState(null)
  const [settings, setSettings] = useState(null)
  const [launch, setLaunch] = useState(null)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [result, setResult] = useState(null)

  const read = useCallback(async (fetchRemote) => {
    setBusy(fetchRemote ? 'checking' : 'loading')
    setError('')
    try {
      const data = await api.updateStatus(fetchRemote)
      setState(data.status)
      setSettings(data.settings)
      setLaunch(data.applied_at_launch || null)
    } catch (problem) {
      setError(problem.message)
    } finally {
      setBusy('')
    }
  }, [])

  useEffect(() => {
    read(false)
  }, [read])

  const install = async () => {
    setBusy('installing')
    setError('')
    setResult(null)
    try {
      const data = await api.updateApply()
      setResult(data)
      setState(data.status)
      if (!data.ok && data.error) setError(data.error)
    } catch (problem) {
      setError(problem.message)
    } finally {
      setBusy('')
    }
  }

  const choose = async (payload) => {
    try {
      const data = await api.updateSettings(payload)
      setSettings(data.settings)
    } catch (problem) {
      setError(problem.message)
    }
  }

  const behind = state?.behind || 0
  const working = Boolean(busy)

  return (
    <Panel
      title="Updates"
      subtitle={
        state?.repo
          ? `${state.branch || 'unknown branch'} · ${state.local_short || '???????'}`
          : 'How this copy gets new versions'
      }
      actions={
        <Button
          size="sm"
          onClick={() => read(true)}
          disabled={working}
        >
          {busy === 'checking' ? 'Checking…' : 'Check now'}
        </Button>
      }
    >
      {busy === 'loading' && !state ? (
        <Spinner label="Reading the installation" />
      ) : null}

      {error ? (
        <Note tone="warn" className="mb-3">
          {error}
        </Note>
      ) : null}

      {state && !state.repo ? (
        <Note tone="info">
          {state.error ||
            'This copy was not installed from a git clone, so it cannot update itself.'}
        </Note>
      ) : null}

      {state?.repo ? (
        <div className="space-y-3">
          {launch?.installed ? (
            <Note tone="good">
              An update was installed when the app started. Restart it to
              finish.
            </Note>
          ) : null}

          {behind === 0 && !state.error ? (
            <Note tone="good">
              Up to date{state.fetched ? ', as of just now' : ''}.
            </Note>
          ) : null}

          {state.error ? <Note tone="warn">{state.error}</Note> : null}

          {behind > 0 ? (
            <>
              <Note tone={state.updatable ? 'info' : 'warn'}>
                {behind} new {behind === 1 ? 'commit' : 'commits'} on{' '}
                origin/{state.branch}.
              </Note>

              <ol className="max-h-56 space-y-1 overflow-y-auto rounded-lg border border-line bg-surface-1 p-2 text-xs">
                {state.commits.map((commit) => (
                  <li key={commit.sha} className="flex gap-2">
                    <code className="shrink-0 text-ink-3">{commit.sha}</code>
                    <span className="shrink-0 text-ink-3">{commit.date}</span>
                    <span className="text-ink-1">{commit.subject}</span>
                  </li>
                ))}
              </ol>

              {state.blocked ? (
                <Note tone="warn">{state.blocked}</Note>
              ) : (
                <Button
                  variant="primary"
                  onClick={install}
                  disabled={working || !state.updatable}
                >
                  {busy === 'installing' ? 'Installing…' : `Install ${behind === 1 ? 'it' : 'them'}`}
                </Button>
              )}
            </>
          ) : null}

          {result ? (
            <div className="space-y-2">
              <ul className="space-y-1 rounded-lg border border-line bg-surface-1 p-2 text-xs">
                {result.steps.map((step, index) => (
                  <li key={index} className="flex gap-2">
                    <span className={step.ok ? 'text-emerald-400' : 'text-rose-400'}>
                      {step.ok ? '✓' : '✕'}
                    </span>
                    <span>
                      <span className="text-ink-1">{step.what}</span>
                      {step.detail ? (
                        <span className="block text-ink-3">{step.detail}</span>
                      ) : null}
                    </span>
                  </li>
                ))}
              </ul>
              {result.rerun_installer ? (
                <Note tone="warn">
                  The conda environment changed in this update. Run the
                  installer again to apply it — <code>./install.sh</code> on
                  macOS and Linux, <code>.\install.ps1</code> on Windows. A
                  second run only adds what is missing.
                </Note>
              ) : null}
              {result.restart_required ? (
                <Note tone="good">
                  Installed. Restart the app to pick it up.
                </Note>
              ) : null}
            </div>
          ) : null}

          {settings ? (
            <div className="space-y-2 border-t border-line pt-3">
              <Checkbox
                label="Look for updates when the app starts"
                hint="One request to the remote, on a background thread. The app opens whether or not it answers."
                checked={settings.check_on_launch}
                disabled={settings.auto_install}
                onChange={(value) => choose({ check_on_launch: value })}
              />
              <Checkbox
                label="Install them automatically"
                hint="Only ever a fast-forward, and never over uncommitted changes. Off by default: code should not change under you in the middle of a study."
                checked={settings.auto_install}
                onChange={(value) => choose({ auto_install: value })}
              />
            </div>
          ) : null}
        </div>
      ) : null}
    </Panel>
  )
}
