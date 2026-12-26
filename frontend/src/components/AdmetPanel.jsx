import React from 'react'
import { Empty, Note, Verdict, cx } from './ui.jsx'

const DESCRIPTOR_ROWS = [
  ['mw', 'Molecular weight', 'Da'],
  ['clogp', 'cLogP (Wildman–Crippen)', ''],
  ['tpsa', 'Topological polar surface area', 'Å²'],
  ['hbd', 'H-bond donors', ''],
  ['hba', 'H-bond acceptors', ''],
  ['rotatable_bonds', 'Rotatable bonds', ''],
  ['aromatic_rings', 'Aromatic rings', ''],
  ['fraction_csp3', 'Fraction sp³', ''],
  ['heavy_atoms', 'Heavy atoms', ''],
  ['formal_charge', 'Formal charge', ''],
  ['qed', 'QED', ''],
  ['sa_score', 'Synthetic accessibility', '/10'],
]

const RULE_ROWS = [
  ['lipinski', 'Lipinski Ro5'],
  ['veber', 'Veber'],
  ['egan', 'Egan'],
  ['ghose', 'Ghose'],
  ['muegge', 'Muegge'],
  ['pfizer_3_75', 'Pfizer 3/75'],
  ['gsk_4_400', 'GSK 4/400'],
]

/**
 * Compound profiling.
 *
 * Descriptors, rules and alerts are shown in separate blocks because they
 * are different kinds of claim: a descriptor is calculated, a rule is a
 * retrospective summary of where oral drugs sat, and an alert is a
 * substructure flag. None of them is a predicted ADMET endpoint, and the
 * panel says so rather than letting the heading imply otherwise.
 */
export default function AdmetPanel({ profile, caveats = [] }) {
  if (!profile) {
    return (
      <Empty title="Select a compound" icon="◈">
        Physicochemical properties and rule-based filters appear here.
      </Empty>
    )
  }
  if (!profile.ok) {
    return <Empty title={profile.name}>{profile.error}</Empty>
  }

  const { descriptors: d, rules: r, alerts } = profile

  return (
    <div className="space-y-4">
      <Note tone="warn">
        Calculated descriptors and published rule sets, not trained ADMET
        predictions. No value here comes from a model.
      </Note>

      <Section title="Absorption and distribution rules">
        <div className="grid gap-2 sm:grid-cols-2">
          <RegionCard
            label="GI absorption"
            value={r.gi_absorption?.value}
            borderline={r.gi_absorption?.borderline}
            detail={r.gi_absorption?.detail}
          />
          <RegionCard
            label="BBB permeation"
            value={r.bbb_permeant?.value}
            borderline={r.bbb_permeant?.borderline}
            detail={r.bbb_permeant?.detail}
          />
        </div>
      </Section>

      <Section title="Descriptors">
        <dl className="divide-y divide-ink-700/60 overflow-hidden rounded-xl border border-ink-600/70">
          {DESCRIPTOR_ROWS.filter(([key]) => d[key] !== undefined && d[key] !== null).map(
            ([key, label, unit]) => (
              <div key={key} className="flex items-baseline justify-between gap-4 px-3 py-1.5">
                <dt className="text-xs text-slate-400">{label}</dt>
                <dd className="tnum font-mono text-xs font-medium text-slate-100">
                  {d[key]}
                  {unit && <span className="ml-1 text-slate-500">{unit}</span>}
                </dd>
              </div>
            ),
          )}
        </dl>
      </Section>

      <Section title="Drug-likeness rules">
        <div className="space-y-1.5">
          {RULE_ROWS.filter(([key]) => r[key]).map(([key, label]) => (
            <div
              key={key}
              className="flex items-start justify-between gap-3 rounded-lg border border-ink-600/60 bg-ink-900/40 px-3 py-2"
            >
              <div className="min-w-0">
                <p className="text-xs font-medium text-slate-200">{label}</p>
                <p className="mt-0.5 text-2xs leading-relaxed text-slate-500">
                  {r[key].detail}
                </p>
              </div>
              <Verdict value={r[key].passed ? 'pass' : 'warn'}>
                {r[key].passed ? 'pass' : 'flag'}
              </Verdict>
            </div>
          ))}
        </div>
      </Section>

      <Section title={`Structural alerts (${alerts.length})`}>
        {alerts.length === 0 ? (
          <p className="text-2xs text-slate-500">
            No PAINS, BRENK or NIH substructure matched.
          </p>
        ) : (
          <>
            <div className="space-y-1">
              {alerts.map((alert, index) => (
                <div
                  key={`${alert.description}-${index}`}
                  className="rounded-lg border border-warn/25 bg-warn/5 px-3 py-1.5"
                >
                  <p className="text-2xs font-medium text-warn/90">{alert.description}</p>
                  <p className="text-2xs text-slate-500">{alert.catalog}</p>
                </div>
              ))}
            </div>
            <Note tone="info" className="mt-2">
              Alerts flag assay-interference or liability substructures, not
              toxicity. Several frequent-hitter classes they match are present in
              approved drugs: a hit is a reason to look, not to discard.
            </Note>
          </>
        )}
      </Section>

      {profile.caveats?.length > 0 && (
        <Section title="What this does not establish">
          <ul className="space-y-1.5">
            {profile.caveats.map((caveat) => (
              <li key={caveat} className="text-2xs leading-relaxed text-slate-500">
                • {caveat}
              </li>
            ))}
          </ul>
        </Section>
      )}
    </div>
  )
}

function Section({ title, children }) {
  return (
    <section>
      <h3 className="mb-2 text-2xs font-semibold uppercase tracking-wider text-slate-400">
        {title}
      </h3>
      {children}
    </section>
  )
}

function RegionCard({ label, value, borderline, detail }) {
  const positive = value === 'high' || value === 'yes'
  return (
    <div
      className={cx(
        'rounded-lg border px-3 py-2.5',
        borderline
          ? 'border-warn/40 bg-warn/5'
          : positive
            ? 'border-good/30 bg-good/5'
            : 'border-ink-600/60 bg-ink-900/40',
      )}
      title={detail}
    >
      <p className="text-2xs font-semibold uppercase tracking-wider text-slate-400">
        {label}
      </p>
      <p
        className={cx(
          'mt-1 font-mono text-lg font-semibold',
          borderline ? 'text-warn' : positive ? 'text-good' : 'text-slate-300',
        )}
      >
        {borderline ? 'undetermined' : (value ?? '—')}
      </p>
      {borderline && (
        <p className="mt-0.5 text-2xs leading-relaxed text-warn/80">
          Close to the region boundary, where this reconstruction of the
          BOILED-Egg is least reliable.
        </p>
      )}
    </div>
  )
}
