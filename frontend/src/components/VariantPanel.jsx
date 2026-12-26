import React from 'react'
import { Empty, Note, Spinner, Verdict, cx } from './ui.jsx'

/**
 * How the receptor's sequence compares with its reference entry.
 *
 * The panel leads with the thing that changes how the whole run should be
 * read: whether the pocket is wild type. A mutation on the surface is
 * reported quietly, a mutation in the binding site loudly, and "not
 * checked" is never dressed up as "clean" -- the three states look
 * different on purpose, because a missing check and a passed check lead to
 * opposite conclusions.
 */
export default function VariantPanel({ data, loading, error }) {
  if (loading) return <Spinner label="Comparing with UniProt" />
  if (error) return <Empty title="Could not compare">{error}</Empty>
  if (!data) {
    return (
      <Empty title="No run open" icon="⌘">
        Open a run to see how its receptor compares with the reference
        sequence.
      </Empty>
    )
  }

  if (!data.available) {
    return (
      <div className="space-y-3">
        <Note tone="warn">Not checked — this is not the same as unchanged.</Note>
        <p className="text-xs leading-relaxed text-slate-400">{data.reason}</p>
      </div>
    )
  }

  const chains = data.chains || []
  if (!chains.length) {
    return <Empty title="No chains were checked" />
  }

  const siteMutations = chains.flatMap((c) => c.site_mutations || [])
  const allMutations = chains.flatMap((c) => c.mutations || [])
  const anyChecked = chains.some((c) => c.ok)

  return (
    <div className="space-y-4">
      {!anyChecked ? (
        <Note tone="warn">
          No chain could be compared against a reference. Mutations in this
          receptor would not be reported.
        </Note>
      ) : siteMutations.length ? (
        <Note tone="bad">
          The binding site carries {siteMutations.length}{' '}
          {siteMutations.length === 1 ? 'mutation' : 'mutations'}:{' '}
          {siteMutations.join(', ')}. Affinities from this receptor describe
          the mutant, not the wild type.
        </Note>
      ) : allMutations.length ? (
        <Note tone="warn">
          {allMutations.length} substitution
          {allMutations.length === 1 ? '' : 's'} away from the reference, none
          in the binding site.
        </Note>
      ) : (
        <Note tone="info">
          Every aligned residue matches the reference sequence.
        </Note>
      )}

      {chains.map((chain) => (
        <ChainBlock key={chain.chain} chain={chain} />
      ))}
    </div>
  )
}

function ChainBlock({ chain }) {
  const mutations = (chain.differences || []).filter(
    (d) => d.kind === 'substitution',
  )
  const insertions = (chain.differences || []).filter(
    (d) => d.kind === 'insertion',
  )

  return (
    <section className="space-y-2">
      <header className="flex items-center justify-between gap-2 border-b border-ink-600/60 pb-1.5">
        <h3 className="text-2xs font-semibold uppercase tracking-wide text-slate-400">
          Chain {chain.chain}
        </h3>
        {chain.ok ? (
          <Verdict value={mutations.length ? 'warn' : 'pass'}>
            {mutations.length ? `${mutations.length} changed` : 'matches'}
          </Verdict>
        ) : (
          <Verdict value="info">not checked</Verdict>
        )}
      </header>

      {!chain.ok ? (
        <p className="text-2xs leading-relaxed text-slate-500">{chain.error}</p>
      ) : (
        <>
          <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-2xs">
            <dt className="text-slate-500">Reference</dt>
            <dd className="font-mono text-slate-300">
              {chain.accession}
              {chain.entry_name ? ` · ${chain.entry_name}` : ''}
            </dd>
            <dt className="text-slate-500">Residues compared</dt>
            <dd className="font-mono text-slate-300">{chain.n_compared}</dd>
          </dl>

          {chain.is_fusion && (
            <Note tone="warn">
              This chain is a fusion: {chain.segments.length} segments, each
              compared against its own reference.
            </Note>
          )}

          {chain.segments?.length > 1 && (
            <ul className="space-y-0.5 text-2xs text-slate-500">
              {chain.segments.map((segment, index) => (
                <li key={index} className="font-mono">
                  {segment.pdb_begin}–{segment.pdb_end} → {segment.accession}
                  {segment.entry_name ? ` (${segment.entry_name})` : ''}
                </li>
              ))}
            </ul>
          )}

          {mutations.length > 0 && (
            <ul className="space-y-1.5">
              {mutations.map((mutation) => (
                <MutationRow key={mutation.label} mutation={mutation} />
              ))}
            </ul>
          )}

          {insertions.length > 0 && (
            <p className="text-2xs leading-relaxed text-slate-500">
              {insertions.length} residue
              {insertions.length === 1 ? '' : 's'} present in the structure but
              not in the reference:{' '}
              <span className="font-mono">
                {insertions.map((d) => d.label).join(', ')}
              </span>
            </p>
          )}

          {chain.notes?.map((note, index) => (
            <p
              key={index}
              className="text-2xs leading-relaxed text-slate-500"
            >
              {note}
            </p>
          ))}
        </>
      )}
    </section>
  )
}

function MutationRow({ mutation }) {
  return (
    <li
      className={cx(
        'rounded-lg border px-2.5 py-2',
        mutation.in_binding_site
          ? 'border-bad/40 bg-bad/5'
          : 'border-ink-600/60 bg-ink-850/40',
      )}
    >
      <div className="flex items-center gap-2">
        <span
          className={cx(
            'font-mono text-xs font-semibold',
            mutation.in_binding_site ? 'text-bad' : 'text-slate-200',
          )}
        >
          {mutation.label}
        </span>
        {mutation.in_binding_site && (
          <Verdict value="fail">binding site</Verdict>
        )}
        {mutation.declared ? (
          <span className="text-2xs lowercase text-slate-500">
            {mutation.declared}
          </span>
        ) : (
          <span className="text-2xs text-warn/80">not declared in SEQADV</span>
        )}
      </div>
      {mutation.reference_annotation && (
        <p className="mt-1 text-2xs leading-relaxed text-slate-400">
          {mutation.reference_annotation}
        </p>
      )}
    </li>
  )
}
