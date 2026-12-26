import React from 'react'

export function cx(...parts) {
  return parts.filter(Boolean).join(' ')
}

export function Panel({ title, subtitle, actions, children, className, bodyClass }) {
  return (
    <section
      className={cx(
        'flex min-h-0 flex-col rounded-xl border border-ink-600/70 bg-ink-850/60',
        className,
      )}
    >
      {(title || actions) && (
        <header className="flex items-start justify-between gap-4 border-b border-ink-600/60 px-4 py-3">
          <div className="min-w-0">
            {title && (
              <h2 className="text-sm font-semibold tracking-tight text-slate-100">{title}</h2>
            )}
            {subtitle && <p className="mt-0.5 text-2xs text-slate-400">{subtitle}</p>}
          </div>
          {actions && <div className="flex shrink-0 items-center gap-2">{actions}</div>}
        </header>
      )}
      <div className={cx('min-h-0 flex-1 overflow-auto p-4', bodyClass)}>{children}</div>
    </section>
  )
}

export function Button({ variant = 'default', className, ...props }) {
  const styles = {
    default:
      'bg-ink-700 text-slate-200 hover:bg-ink-600 border-ink-500/70',
    primary:
      'bg-accent/15 text-accent-soft hover:bg-accent/25 border-accent/40',
    danger: 'bg-bad/10 text-bad hover:bg-bad/20 border-bad/40',
    ghost: 'bg-transparent text-slate-400 hover:text-slate-200 border-transparent hover:border-ink-600',
  }
  return (
    <button
      type="button"
      className={cx(
        'inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-medium',
        'transition-colors disabled:cursor-not-allowed disabled:opacity-40',
        styles[variant],
        className,
      )}
      {...props}
    />
  )
}

export function Field({ label, hint, children, className }) {
  return (
    <label className={cx('block', className)}>
      <span className="mb-1 block text-2xs font-medium uppercase tracking-wider text-slate-400">
        {label}
      </span>
      {children}
      {hint && <span className="mt-1 block text-2xs leading-relaxed text-slate-500">{hint}</span>}
    </label>
  )
}

const inputBase =
  'w-full rounded-lg border border-ink-600 bg-ink-900/80 px-3 py-2 text-sm text-slate-100 ' +
  'placeholder:text-slate-600 focus:border-accent/60 focus:outline-none'

export function Input(props) {
  return <input {...props} className={cx(inputBase, props.className)} />
}

export function Textarea(props) {
  return <textarea {...props} className={cx(inputBase, 'font-mono text-xs', props.className)} />
}

export function Select(props) {
  return <select {...props} className={cx(inputBase, 'appearance-none', props.className)} />
}

// Verdict pill. Encodes state in form as well as colour so it survives a
// greyscale print and is not the only cue for a colour-blind reader.
export function Verdict({ value, children }) {
  const map = {
    PASS: ['border-good/40 bg-good/10 text-good', '✓'],
    pass: ['border-good/40 bg-good/10 text-good', '✓'],
    FAIL: ['border-bad/40 bg-bad/10 text-bad', '✕'],
    fail: ['border-bad/40 bg-bad/10 text-bad', '✕'],
    WARN: ['border-warn/40 bg-warn/10 text-warn', '!'],
    warn: ['border-warn/40 bg-warn/10 text-warn', '!'],
    info: ['border-accent/40 bg-accent/10 text-accent-soft', 'i'],
  }
  const [style, glyph] = map[value] || map.info
  return (
    <span
      className={cx(
        'inline-flex items-center gap-1 rounded-md border px-1.5 py-0.5 text-2xs font-semibold',
        style,
      )}
    >
      <span aria-hidden="true">{glyph}</span>
      {children}
    </span>
  )
}

export function Empty({ title, children, icon }) {
  return (
    <div className="flex h-full min-h-[12rem] flex-col items-center justify-center px-6 text-center">
      {icon && <div className="mb-3 text-2xl opacity-40">{icon}</div>}
      <p className="text-sm font-medium text-slate-300">{title}</p>
      {children && (
        <p className="mt-1.5 max-w-sm text-xs leading-relaxed text-slate-500">{children}</p>
      )}
    </div>
  )
}

export function Spinner({ label }) {
  return (
    <div className="flex items-center gap-2 text-xs text-slate-400">
      <span className="h-3 w-3 animate-spin rounded-full border-2 border-ink-500 border-t-accent" />
      {label}
    </div>
  )
}

// A short, dismissible explanation. Used wherever a number needs a caveat
// attached to it rather than buried in documentation.
export function Note({ tone = 'info', children, className }) {
  const tones = {
    info: 'border-accent/25 bg-accent/5 text-slate-300',
    warn: 'border-warn/30 bg-warn/5 text-warn/90',
    bad: 'border-bad/30 bg-bad/5 text-bad/90',
  }
  return (
    <p
      className={cx(
        'rounded-lg border px-3 py-2 text-2xs leading-relaxed',
        tones[tone],
        className,
      )}
    >
      {children}
    </p>
  )
}
