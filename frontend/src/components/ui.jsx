import React from 'react'

export function cx(...parts) {
  return parts.filter(Boolean).join(' ')
}

/** The chevron used by every collapsible thing, so they all turn alike. */
export function Chevron({ open, className }) {
  return (
    <svg
      viewBox="0 0 16 16"
      aria-hidden="true"
      data-open={open ? 'true' : 'false'}
      className={cx('chevron h-3.5 w-3.5 shrink-0 text-ink-3', className)}
    >
      <path
        d="M6 4l4 4-4 4"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.75"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  )
}

/**
 * A region that animates open and shut without anyone measuring it.
 *
 * The content stays mounted when shut, which is deliberate: a 3D viewer or
 * a loaded table inside a collapsed section should not have to rebuild
 * itself every time somebody glances at it. `unmount` opts out for content
 * that is expensive to keep alive.
 */
export function Disclosure({ open, children, className, unmount = false }) {
  return (
    <div data-open={open ? 'true' : 'false'} className={cx('disclosure', className)}>
      <div className="disclosure-inner">{(!unmount || open) && children}</div>
    </div>
  )
}

export function Panel({
  title,
  subtitle,
  actions,
  children,
  className,
  bodyClass,
  collapsible = false,
  defaultOpen = true,
  badge,
}) {
  const [open, setOpen] = React.useState(defaultOpen)
  const canCollapse = collapsible && Boolean(title)
  const shown = !canCollapse || open

  // Does this panel fill the space it is given, or is it sized by what is
  // in it? The three panels that fill -- the ranked table, the log, the
  // environment list -- say so by passing flex-1, and they need min-h-0
  // and a basis of 0 so their body scrolls internally instead of growing.
  //
  // Everything else must be sized by its content and must not be shrunk
  // below it. Applying the filling layout to all of them was wrong in a
  // way that only showed when space ran short: a flex item with basis 0
  // contributes nothing to its parent's min-content height, so a small
  // panel sharing a column with a filling one was squeezed to its own
  // borders. The export panel below the ranked table came out 2px tall
  // with data-open="true" -- open, with its content rendered, measured at
  // zero height and off-screen. It read as a button that does nothing.
  const fills = /\bflex-1\b/.test(className || '')

  // A third case the two above do not cover: a panel sized by its content
  // but with a ceiling, which the ranked table uses -- it should show a
  // two-row table whole rather than through a slot, and a 500-compound
  // table by scrolling rather than by pushing the page down a screen and
  // a half. Content-sized panels have no scroller, so once such a panel
  // reaches its cap the overflow has nowhere to go: it was hiding 34px of
  // the table with no way to reach it. A ceiling implies a scroller.
  const capped = /\bmax-h-/.test(className || '')
  const bodyLayout =
    fills || capped ? 'min-h-0 flex-1 overflow-auto p-4' : 'p-4'

  const heading = (
    <div className="flex min-w-0 items-center gap-2">
      {canCollapse && <Chevron open={shown} />}
      <div className="min-w-0 text-left">
        {title && (
          <h2 className="text-sm font-semibold tracking-tight text-ink-1">{title}</h2>
        )}
        {subtitle && <p className="mt-0.5 text-xs text-ink-2">{subtitle}</p>}
      </div>
      {badge != null && (
        <span className="ml-1 shrink-0 rounded-full bg-surface-2 px-2 py-0.5 text-[11px] font-medium text-ink-2 tnum">
          {badge}
        </span>
      )}
    </div>
  )

  return (
    <section
      className={cx(
        'flex flex-col rounded-xl border border-line bg-surface-1 shadow-panel',
        fills ? 'min-h-0' : 'shrink-0',
        className,
      )}
    >
      {(title || actions) && (
        <header
          className={cx(
            'flex items-start justify-between gap-4 px-4 py-3',
            shown ? 'border-b border-line' : '',
          )}
        >
          {canCollapse ? (
            <button
              type="button"
              onClick={() => setOpen((v) => !v)}
              aria-expanded={shown}
              className="settle -m-1 flex min-w-0 flex-1 items-center rounded-lg p-1 text-left hover:bg-surface-2"
            >
              {heading}
            </button>
          ) : (
            heading
          )}
          {actions && <div className="flex shrink-0 items-center gap-2">{actions}</div>}
        </header>
      )}
      {canCollapse ? (
        <Disclosure open={shown} className={fills ? 'min-h-0 flex-1' : undefined}>
          <div className={cx(bodyLayout, bodyClass)}>{children}</div>
        </Disclosure>
      ) : (
        <div className={cx(bodyLayout, bodyClass)}>{children}</div>
      )}
    </section>
  )
}

/**
 * An inline collapsible section: a row you click, and content below it.
 * Used for the things that clutter a page when always open -- advanced
 * options, the full list of checks, a long caveat.
 */
export function Fold({
  label,
  hint,
  badge,
  tone,
  defaultOpen = false,
  children,
  className,
}) {
  const [open, setOpen] = React.useState(defaultOpen)
  const tones = {
    warn: 'text-warn',
    bad: 'text-bad',
    good: 'text-good',
  }
  return (
    <div className={cx('rounded-lg border border-line bg-surface-1', className)}>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="settle flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left hover:bg-surface-2"
      >
        <Chevron open={open} />
        <span
          className={cx(
            'min-w-0 flex-1 truncate text-xs font-medium',
            tone ? tones[tone] : 'text-ink-1',
          )}
        >
          {label}
        </span>
        {badge != null && (
          <span className="shrink-0 rounded-full bg-surface-2 px-2 py-0.5 text-[11px] text-ink-2 tnum">
            {badge}
          </span>
        )}
        {hint && !open && (
          <span className="hidden shrink-0 text-[11px] text-ink-3 sm:block">{hint}</span>
        )}
      </button>
      <Disclosure open={open}>
        <div className="border-t border-line px-3 py-2.5">{children}</div>
      </Disclosure>
    </div>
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
