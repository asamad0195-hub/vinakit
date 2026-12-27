import React from 'react'

export function cx(...parts) {
  return parts.filter(Boolean).join(' ')
}

export function Panel({ title, subtitle, actions, children, className, bodyClass }) {
  return (
    <section
      className={cx(
        'flex min-h-0 flex-col rounded-xl border border-line bg-surface-1 shadow-panel',
        className,
      )}
    >
      {(title || actions) && (
        <header className="flex items-start justify-between gap-4 border-b border-line px-4 py-3">
          <div className="min-w-0">
            {title && (
              <h2 className="text-sm font-semibold tracking-tight text-ink-1">{title}</h2>
            )}
            {subtitle && <p className="mt-0.5 text-xs text-ink-2">{subtitle}</p>}
          </div>
          {actions && <div className="flex shrink-0 items-center gap-2">{actions}</div>}
        </header>
      )}
      <div className={cx('min-h-0 flex-1 overflow-auto p-4', bodyClass)}>{children}</div>
    </section>
  )
}

export function Button({ variant = 'default', size = 'md', className, ...props }) {
  const styles = {
    default:
      'border-line-strong bg-surface-1 text-ink-1 hover:bg-surface-2 active:bg-surface-3',
    primary:
      'border-accent bg-accent text-white hover:brightness-110 active:brightness-95',
    quiet:
      'border-line bg-surface-2 text-ink-1 hover:bg-surface-3',
    danger:
      'border-bad/50 bg-bad-wash text-bad hover:brightness-95',
    ghost:
      'border-transparent bg-transparent text-ink-2 hover:bg-surface-2 hover:text-ink-1',
  }
  const sizes = {
    sm: 'px-2.5 py-1 text-2xs',
    md: 'px-3 py-1.5 text-xs',
    lg: 'px-4 py-2 text-sm',
  }
  return (
    <button
      type="button"
      className={cx(
        'inline-flex items-center justify-center gap-1.5 rounded-lg border font-medium',
        'transition disabled:cursor-not-allowed disabled:opacity-45',
        sizes[size],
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
      {label && (
        <span className="mb-1.5 block text-xs font-semibold text-ink-1">{label}</span>
      )}
      {children}
      {hint && <span className="mt-1.5 block text-xs leading-relaxed text-ink-2">{hint}</span>}
    </label>
  )
}

const inputBase =
  'w-full rounded-lg border border-line-strong bg-surface-1 px-3 py-2 text-sm text-ink-1 ' +
  'placeholder:text-ink-3 focus:border-accent focus:outline-none'

export function Input(props) {
  return <input {...props} className={cx(inputBase, props.className)} />
}

export function Textarea(props) {
  return <textarea {...props} className={cx(inputBase, 'font-mono text-xs', props.className)} />
}

export function Select(props) {
  return <select {...props} className={cx(inputBase, 'pr-8', props.className)} />
}

export function Checkbox({ label, hint, checked, onChange, disabled }) {
  return (
    <label
      className={cx(
        'flex cursor-pointer items-start gap-2.5 rounded-lg px-2 py-1.5',
        disabled ? 'cursor-not-allowed opacity-50' : 'hover:bg-surface-2',
      )}
    >
      <input
        type="checkbox"
        checked={checked}
        disabled={disabled}
        onChange={(e) => onChange?.(e.target.checked)}
        className="mt-0.5 h-3.5 w-3.5 shrink-0 accent-[rgb(var(--accent))]"
      />
      <span className="min-w-0">
        <span className="block text-xs font-medium text-ink-1">{label}</span>
        {hint && <span className="mt-0.5 block text-xs leading-snug text-ink-2">{hint}</span>}
      </span>
    </label>
  )
}

// Verdict pill. Encodes state in form as well as colour so it survives a
// greyscale print and is not the only cue for a colour-blind reader.
export function Verdict({ value, children }) {
  const map = {
    PASS: ['border-good/40 bg-good-wash text-good', '✓'],
    pass: ['border-good/40 bg-good-wash text-good', '✓'],
    FAIL: ['border-bad/40 bg-bad-wash text-bad', '✕'],
    fail: ['border-bad/40 bg-bad-wash text-bad', '✕'],
    WARN: ['border-warn/40 bg-warn-wash text-warn', '!'],
    warn: ['border-warn/40 bg-warn-wash text-warn', '!'],
    info: ['border-accent/40 bg-accent-wash text-accent-strong', 'i'],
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

export function Empty({ title, children, icon, action }) {
  return (
    <div className="flex h-full min-h-[12rem] flex-col items-center justify-center px-6 text-center">
      {icon && <div className="mb-3 text-2xl text-ink-3">{icon}</div>}
      <p className="text-sm font-semibold text-ink-1">{title}</p>
      {children && (
        <p className="mt-1.5 max-w-sm text-xs leading-relaxed text-ink-2">{children}</p>
      )}
      {action && <div className="mt-4">{action}</div>}
    </div>
  )
}

export function Spinner({ label }) {
  return (
    <div className="flex items-center gap-2 text-xs text-ink-2">
      <span className="h-3 w-3 animate-spin rounded-full border-2 border-line-strong border-t-accent" />
      {label}
    </div>
  )
}

// A short explanation. Used wherever a number needs a caveat attached to it
// rather than buried in documentation.
export function Note({ tone = 'info', children, className }) {
  const tones = {
    info: 'border-accent/30 bg-accent-wash text-ink-1',
    good: 'border-good/40 bg-good-wash text-ink-1',
    warn: 'border-warn/40 bg-warn-wash text-ink-1',
    bad: 'border-bad/40 bg-bad-wash text-ink-1',
    plain: 'border-line bg-surface-2 text-ink-2',
  }
  return (
    <p
      className={cx(
        'rounded-lg border px-3 py-2 text-xs leading-relaxed',
        tones[tone],
        className,
      )}
    >
      {children}
    </p>
  )
}

export function Stat({ label, value, unit, tone }) {
  const tones = { good: 'text-good', warn: 'text-warn', bad: 'text-bad' }
  return (
    <div className="rounded-lg border border-line bg-surface-2 px-3 py-2">
      <div className="text-2xs font-medium uppercase tracking-wide text-ink-2">{label}</div>
      <div className={cx('tnum mt-0.5 text-lg font-semibold', tones[tone] || 'text-ink-1')}>
        {value}
        {unit && <span className="ml-1 text-xs font-normal text-ink-2">{unit}</span>}
      </div>
    </div>
  )
}

/**
 * A modal overlay with a way out.
 *
 * This exists because the app runs in a native window with no address bar
 * and no back button. Anything that fills the screen must carry its own
 * exit or the user is stuck: hence a visible Close, a click on the
 * backdrop, and Escape. The listener is on the document rather than the
 * panel so that Escape works without the panel having focus first.
 */
export function Lightbox({ title, subtitle, actions, onClose, children }) {
  React.useEffect(() => {
    function onKey(event) {
      if (event.key === 'Escape') onClose()
    }
    document.addEventListener('keydown', onKey)
    // A modal that lets the page behind it scroll reads as a rendering bug.
    const previous = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      document.removeEventListener('keydown', onKey)
      document.body.style.overflow = previous
    }
  }, [onClose])

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/55 p-6 backdrop-blur-sm"
      onClick={onClose}
      role="presentation"
    >
      <div
        className="flex max-h-full w-full max-w-6xl flex-col overflow-hidden rounded-2xl border border-line bg-surface-0 shadow-2xl"
        onClick={(event) => event.stopPropagation()}
        role="dialog"
        aria-modal="true"
        aria-label={title}
      >
        <header className="flex items-start justify-between gap-4 border-b border-line px-4 py-3">
          <div className="min-w-0">
            <p className="truncate text-sm font-semibold text-ink-1">{title}</p>
            {subtitle && (
              <p className="mt-0.5 truncate text-2xs text-ink-2">{subtitle}</p>
            )}
          </div>
          <div className="flex shrink-0 items-center gap-2">
            {actions}
            <Button size="sm" variant="ghost" onClick={onClose}>
              Close ⎋
            </Button>
          </div>
        </header>
        <div className="min-h-0 flex-1 overflow-auto p-4">{children}</div>
      </div>
    </div>
  )
}
