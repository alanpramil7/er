import { zodResolver } from '@hookform/resolvers/zod'
import { keepPreviousData, useMutation, useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { useForm } from 'react-hook-form'
import { Link, useParams } from 'react-router'
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { z } from 'zod'

import {
  ApiError,
  api,
  type CompanyProfile,
  type EvaluationReport,
  type OperationPreview,
  type OperationPreviewRequest,
  type OperationState,
  type RelationshipItem,
  type SearchResponse,
  type StewardshipReview,
} from './api'
import { useAppContext } from './App'
import { demoApi, DEMO_COMPANY_ID } from './demoData'

function PageHeader({ eyebrow, title, description, actions }: { eyebrow: string; title: string; description: string; actions?: React.ReactNode }) {
  return (
    <header className="page-header">
      <div><p className="eyebrow">{eyebrow}</p><h1>{title}</h1><p className="page-description">{description}</p></div>
      {actions && <div className="page-actions">{actions}</div>}
    </header>
  )
}

function StatusBadge({ label, tone = 'neutral' }: { label: string; tone?: 'good' | 'warning' | 'critical' | 'neutral' | 'info' }) {
  const symbol = tone === 'good' ? '✓' : tone === 'warning' ? '!' : tone === 'critical' ? '×' : tone === 'info' ? 'i' : '•'
  return <span className={`status-badge ${tone}`}><span aria-hidden="true">{symbol}</span>{label.replaceAll('_', ' ')}</span>
}

function ConfidenceBadge({ band }: { band: string }) {
  const tone = band === 'exact' || band === 'verified' ? 'good' : band === 'high' ? 'info' : band === 'medium' || band === 'review' ? 'warning' : 'neutral'
  return <StatusBadge label={`Resolution: ${band}`} tone={tone} />
}

function formatDate(value: string | undefined) {
  if (!value) return '—'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' }).format(date)
}

function ErrorState({ error, title = 'Unable to load this view' }: { error: unknown; title?: string }) {
  const apiError = error instanceof ApiError ? error : null
  return (
    <section className="state-panel error-state" role="alert">
      <span className="state-icon" aria-hidden="true">×</span>
      <div><h2>{title}</h2><p>{error instanceof Error ? error.message : 'An unexpected error occurred.'}</p>
        {apiError?.traceId && <p className="mono">Trace {apiError.traceId}</p>}
        {apiError?.status === 401 && <p>Open the development actor & token panel and provide a valid local JWT, or explicitly enable demo data.</p>}
      </div>
    </section>
  )
}

function LoadingState({ label = 'Loading data' }: { label?: string }) {
  return <div className="state-panel loading-state" role="status"><span className="spinner" aria-hidden="true" /><div><strong>{label}</strong><p>Keeping the layout stable while the request completes.</p></div></div>
}

function EmptyState({ title, description }: { title: string; description: string }) {
  return <section className="state-panel empty-state"><span className="state-icon" aria-hidden="true">○</span><div><h2>{title}</h2><p>{description}</p></div></section>
}

const searchSchema = z.object({
  query: z.string().trim().min(2, 'Enter at least two characters.').max(500, 'Query is too long.'),
})
type SearchForm = z.infer<typeof searchSchema>

export function SearchPage() {
  const { auth, demoMode } = useAppContext()
  const [submittedQuery, setSubmittedQuery] = useState<string | null>(null)
  const { register, handleSubmit, formState: { errors }, setValue } = useForm<SearchForm>({
    resolver: zodResolver(searchSchema),
    defaultValues: { query: 'name:"acme bank" country:GB -status:closed' },
  })

  const result = useQuery({
    queryKey: ['search', demoMode, submittedQuery],
    queryFn: () => demoMode
      ? demoApi.search({ query: submittedQuery!, limit: 20 })
      : api.search(auth, { query: submittedQuery!, limit: 20 }),
    enabled: submittedQuery !== null,
    placeholderData: keepPreviousData,
    staleTime: 15_000,
  })

  const submit = ({ query }: SearchForm) => setSubmittedQuery(query)
  const examples = ['lei:5493001KJTIIGC8Y1R12', 'name:"acme bank" country:GB', 'domain:acmebank.co.uk', 'acme -status:closed']

  return (
    <div className="page search-page">
      <PageHeader eyebrow="Search plane" title="Find a canonical company" description="Use names, identifiers, domains, locations, and exclusions. Results rank relevance; identity confidence is shown separately." />
      <section className="search-workspace" aria-label="Company search">
        <form className="search-form" onSubmit={handleSubmit(submit)}>
          <span className="search-leading-icon" aria-hidden="true">⌕</span>
          <label className="sr-only" htmlFor="company-query">Search companies</label>
          <input id="company-query" {...register('query')} aria-describedby="query-help query-error" autoComplete="off" spellCheck="false" placeholder={'name:"acme bank" country:GB -status:closed'} />
          <kbd>/</kbd>
          <button className="primary-button" type="submit">Search</button>
        </form>
        {errors.query && <p id="query-error" className="form-error">{errors.query.message}</p>}
        <details className="syntax-help" id="query-help">
          <summary>Search syntax and examples</summary>
          <div className="syntax-content">
            <div><strong>Fields</strong><code>name:</code> <code>lei:</code> <code>registration:</code> <code>domain:</code> <code>country:</code> <code>status:</code></div>
            <div><strong>Operators</strong><span>Quotes keep phrases together. Prefix a filter with <code>-</code> to exclude it.</span></div>
            <div className="example-chips">{examples.map((example) => <button type="button" key={example} onClick={() => setValue('query', example)}>{example}</button>)}</div>
          </div>
        </details>
      </section>

      {!submittedQuery && <EmptyState title="Ready to search" description="Submit the query above. Demo data is used only when the Demo data switch is visibly enabled." />}
      {result.isLoading && <LoadingState label="Searching companies" />}
      {result.isError && <ErrorState error={result.error} title="Search request failed" />}
      {result.data && (
        <SearchResults data={result.data} stale={result.isFetching} query={submittedQuery ?? ''} />
      )}
    </div>
  )
}

function SearchResults({ data, stale, query }: { data: SearchResponse; stale: boolean; query: string }) {
  return (
    <section className={`search-results ${stale ? 'is-stale' : ''}`} aria-live="polite" aria-busy={stale}>
      <div className="results-toolbar">
        <div><strong>{data.total} {data.total === 1 ? 'company' : 'companies'}</strong><span>{data.tookMs} ms</span><span>Projection age {data.projectionFreshnessSeconds}s</span></div>
        {stale && <StatusBadge label="Refreshing — previous results shown" tone="info" />}
      </div>
      <div className="parsed-summary">
        <span className="summary-label">Parsed query</span>
        {data.parsed.terms.map((term) => <span className="query-chip" key={`term-${term}`}>term · {term}</span>)}
        {data.parsed.filters.map((filter, index) => <span className={`query-chip ${filter.excluded ? 'excluded' : ''}`} key={`${filter.field}-${filter.value}-${index}`}>{filter.excluded ? 'exclude' : filter.field} · {filter.value}</span>)}
        {!data.parsed.terms.length && !data.parsed.filters.length && <span className="muted">No structured tokens detected in “{query}”.</span>}
      </div>
      {!data.items.length ? <EmptyState title="No companies found" description="Try a broader name, remove a filter, or search an authoritative identifier." /> : (
        <div className="result-list">
          {data.items.map((item, index) => (
            <article className="result-card" key={item.companyId}>
              <div className="result-rank" aria-label={`Result ${index + 1}`}>{index + 1}</div>
              <div className="result-main">
                <div className="result-title-row">
                  <div><h2><Link to={`/companies/${item.companyId}`}>{item.preferredName}</Link></h2><p>{item.legalForm} · {item.jurisdiction} · Entity v{item.entityVersion}</p></div>
                  <StatusBadge label={item.status} tone={item.status === 'active' ? 'good' : 'neutral'} />
                </div>
                <dl className="matched-fields">
                  {item.matchedFields.map((field) => <div key={`${field.field}-${field.value}`}><dt>{field.field}</dt><dd>{field.value}</dd></div>)}
                </dl>
              </div>
              <div className="result-signals">
                <div className="relevance-score"><span>Search relevance</span><strong>{Math.round(item.searchRelevance * 100)}<small>/100</small></strong><div className="score-track" aria-hidden="true"><span style={{ width: `${item.searchRelevance * 100}%` }} /></div></div>
                <ConfidenceBadge band={item.resolutionConfidenceBand} />
                <p>Updated {formatDate(item.updatedAt)}</p>
              </div>
            </article>
          ))}
        </div>
      )}
    </section>
  )
}

export function CompanyPage() {
  const { companyId = DEMO_COMPANY_ID } = useParams()
  const { auth, demoMode } = useAppContext()
  const [relationshipTypes, setRelationshipTypes] = useState<string[]>([])
  const profile = useQuery({ queryKey: ['profile', demoMode, companyId], queryFn: () => demoMode ? demoApi.profile() : api.profile(auth, companyId) })
  const records = useQuery({ queryKey: ['source-records', demoMode, companyId], queryFn: () => demoMode ? demoApi.sourceRecords() : api.sourceRecords(auth, companyId) })
  const decisions = useQuery({ queryKey: ['decision-history', demoMode, companyId], queryFn: () => demoMode ? demoApi.decisionHistory() : api.decisionHistory(auth, companyId) })
  const relationships = useQuery({
    queryKey: ['relationships', demoMode, companyId, relationshipTypes],
    queryFn: () => demoMode ? demoApi.relationships(relationshipTypes) : api.relationships(auth, companyId, relationshipTypes),
    placeholderData: keepPreviousData,
  })

  if (profile.isLoading) return <div className="page"><LoadingState label="Loading company profile" /></div>
  if (profile.isError) return <div className="page"><ErrorState error={profile.error} /></div>
  if (!profile.data) return null

  return (
    <div className="page company-page">
      <PageHeader eyebrow="Canonical identity" title={profile.data.preferred_name} description={`${profile.data.legal_form ?? 'Legal entity'} · ${profile.data.jurisdiction ?? 'Unknown jurisdiction'} · Stable ID ${profile.data.company_id}`} actions={<ConfidenceBadge band={profile.data.resolution_confidence.band} />} />
      <FreshnessStrip profile={profile.data} stale={profile.isFetching || relationships.isFetching} />
      <section className="profile-grid">
        <article className="panel profile-overview">
          <div className="panel-heading"><div><p className="eyebrow">Current version</p><h2>Company profile</h2></div><span className="version-token">v{profile.data.entity_version}</span></div>
          <dl className="definition-grid">
            <div><dt>Status</dt><dd><StatusBadge label={profile.data.status} tone={profile.data.status === 'active' ? 'good' : 'neutral'} /></dd></div>
            <div><dt>Residency</dt><dd>{profile.data.residency_partition}</dd></div>
            <div><dt>Classification</dt><dd>{profile.data.security_classification}</dd></div>
            <div><dt>Updated</dt><dd>{formatDate(profile.data.updated_at)}</dd></div>
          </dl>
          <h3>Names and aliases</h3>
          <ul className="attribute-list">{profile.data.names.map((name) => <li key={`${name.name_type}-${name.raw_name}`}><div><strong>{name.raw_name}</strong><span>{name.name_type} · {name.language_code ?? 'und'} / {name.script_code ?? 'unknown script'}</span></div>{name.preferred && <StatusBadge label="preferred" tone="info" />}</li>)}</ul>
          <h3>Addresses and domains</h3>
          <ul className="plain-list">{profile.data.addresses.map((address) => <li key={address}>{address}</li>)}{profile.data.domains.map((domain) => <li key={domain}><a href={`https://${domain}`}>{domain}</a></li>)}</ul>
        </article>
        <article className="panel provenance-panel">
          <div className="panel-heading"><div><p className="eyebrow">Provenance</p><h2>Authoritative identifiers</h2></div></div>
          <div className="identifier-list">{profile.data.identifiers.map((identifier) => <div className="identifier-card" key={`${identifier.identifier_type}-${identifier.normalized_value}`}><div><span>{identifier.identifier_type.replaceAll('_', ' ')}</span><strong>{identifier.raw_value}</strong></div><StatusBadge label={identifier.verification_status} tone={identifier.verification_status === 'verified' ? 'good' : 'warning'} /><dl><div><dt>Authority</dt><dd>{identifier.authority ?? '—'}</dd></div><div><dt>Jurisdiction</dt><dd>{identifier.jurisdiction_code ?? 'Global'}</dd></div><div><dt>Authoritative</dt><dd>{identifier.authoritative ? 'Yes' : 'No'}</dd></div></dl></div>)}</div>
          <div className="version-timeline"><h3>Version and freshness</h3><ol><li><span>Entity version {profile.data.entity_version}</span><time>{formatDate(profile.data.updated_at)}</time></li><li><span>Search projection {profile.data.projection_version ?? '—'}</span><time>{formatDate(profile.data.projection_updated_at)}</time></li></ol></div>
        </article>
      </section>

      <RelationshipSection items={relationships.data?.items ?? []} loading={relationships.isLoading} error={relationships.error} stale={relationships.isFetching && !!relationships.data} selectedTypes={relationshipTypes} onTypesChange={setRelationshipTypes} />

      <section className="two-column-sections">
        <article className="panel"><div className="panel-heading"><div><p className="eyebrow">Immutable observations</p><h2>Source records</h2></div><span>{records.data?.items.length ?? 0}</span></div>{records.isLoading ? <LoadingState label="Loading source records" /> : records.isError ? <ErrorState error={records.error} /> : <SourceRecordTable items={records.data?.items ?? []} />}</article>
        <article className="panel"><div className="panel-heading"><div><p className="eyebrow">Audit trail</p><h2>Decision history</h2></div><span>{decisions.data?.items.length ?? 0}</span></div>{decisions.isLoading ? <LoadingState label="Loading decisions" /> : decisions.isError ? <ErrorState error={decisions.error} /> : <DecisionTimeline items={decisions.data?.items ?? []} />}</article>
      </section>
    </div>
  )
}

function FreshnessStrip({ profile, stale }: { profile: CompanyProfile; stale: boolean }) {
  const ageSeconds = Math.max(0, Math.floor((Date.now() - new Date(profile.updated_at).getTime()) / 1000))
  return <div className={`freshness-strip ${stale ? 'is-stale' : ''}`} role="status"><span className="freshness-dot" aria-hidden="true" /><strong>{stale ? 'Refreshing authoritative state' : 'Authoritative profile loaded'}</strong><span>Entity v{profile.entity_version}</span><span>Updated {ageSeconds < 120 ? `${ageSeconds}s ago` : formatDate(profile.updated_at)}</span>{profile.projection_version !== undefined && <span>Projection v{profile.projection_version}</span>}</div>
}

function SourceRecordTable({ items }: { items: Awaited<ReturnType<typeof demoApi.sourceRecords>>['items'] }) {
  if (!items.length) return <EmptyState title="No source records" description="No visible source observations are assigned to this company." />
  return <div className="table-scroll"><table><thead><tr><th>Source</th><th>Native key</th><th>Version</th><th>Assignment</th><th>Ingested</th></tr></thead><tbody>{items.map((item) => <tr key={item.source_record_id}><td><strong>{item.source_system}</strong><small className="mono">{item.source_record_id.slice(0, 8)}…</small></td><td className="mono">{item.source_native_key}</td><td>{item.source_version}</td><td><StatusBadge label={item.assignment_status} tone={item.assignment_status === 'pinned' ? 'info' : 'good'} /></td><td>{formatDate(item.ingested_at)}</td></tr>)}</tbody></table></div>
}

function DecisionTimeline({ items }: { items: Awaited<ReturnType<typeof demoApi.decisionHistory>>['items'] }) {
  if (!items.length) return <EmptyState title="No decisions" description="No visible resolution decisions are recorded for this company." />
  return <ol className="decision-timeline">{items.map((item) => <li key={item.decision_id}><span className="timeline-marker" aria-hidden="true" /><div className="decision-title"><strong>{item.decision.replaceAll('_', ' ')}</strong><ConfidenceBadge band={item.confidence_band} /></div><p>{item.reason_code.replaceAll('_', ' ')}</p><dl><div><dt>Origin</dt><dd>{item.decision_origin}</dd></div><div><dt>Rules</dt><dd>{item.ruleset_version}</dd></div><div><dt>Model</dt><dd>{item.model_version ?? 'Deterministic'}</dd></div></dl><time>{formatDate(item.created_at)}</time></li>)}</ol>
}

const directionIcon = { incoming: '←', outgoing: '→', related: '↔' }

function RelationshipSection({ items, loading, error, stale, selectedTypes, onTypesChange }: { items: RelationshipItem[]; loading: boolean; error: unknown; stale: boolean; selectedTypes: string[]; onTypesChange: (types: string[]) => void }) {
  const allTypes = ['parent_of', 'subsidiary_of', 'owns_account', 'beneficial_owner', 'subject_of', 'mentioned_in', 'shares_address']
  const [focused, setFocused] = useState<RelationshipItem | null>(null)
  const cappedItems = items.slice(0, 100)
  const width = 920
  const height = 410
  const center = { x: width / 2, y: height / 2 }
  const positions = cappedItems.map((item, index) => {
    const angle = -Math.PI / 2 + (index * Math.PI * 2) / Math.max(cappedItems.length, 1)
    const ring = index % 2 === 0 ? 154 : 182
    return { item, x: center.x + Math.cos(angle) * ring, y: center.y + Math.sin(angle) * ring }
  })
  const toggleType = (type: string) => onTypesChange(selectedTypes.includes(type) ? selectedTypes.filter((value) => value !== type) : [...selectedTypes, type])

  return <section className="panel relationship-panel"><div className="panel-heading"><div><p className="eyebrow">Bounded one-hop view</p><h2>Relationships</h2><p>Up to 100 authorized first-degree relationships. Arrows show direction relative to this company.</p></div><span>{cappedItems.length} / 100</span></div>
    <div className="filter-row" aria-label="Relationship filters"><span>Type</span>{allTypes.map((type) => <label key={type}><input type="checkbox" checked={selectedTypes.includes(type)} onChange={() => toggleType(type)} />{type.replaceAll('_', ' ')}</label>)}{selectedTypes.length > 0 && <button className="text-button" type="button" onClick={() => onTypesChange([])}>Clear</button>}</div>
    {loading ? <LoadingState label="Loading relationships" /> : error ? <ErrorState error={error} /> : !items.length ? <EmptyState title="No relationships in this slice" description="Clear filters or confirm the actor has access to related records." /> : <>
      <div className={`graph-wrap ${stale ? 'is-stale' : ''}`}>
        <svg className="relationship-graph" viewBox={`0 0 ${width} ${height}`} role="img" aria-labelledby="graph-title graph-desc">
          <title id="graph-title">One-hop relationship graph</title><desc id="graph-desc">ACME Bank at the center, connected to {cappedItems.length} authorized companies and records. An equivalent table follows.</desc>
          <defs><marker id="arrow-out" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto"><path d="M0,0 L8,4 L0,8 z" className="arrow-marker" /></marker><marker id="arrow-in" markerWidth="8" markerHeight="8" refX="1" refY="4" orient="auto-start-reverse"><path d="M0,0 L8,4 L0,8 z" className="arrow-marker" /></marker></defs>
          {positions.map(({ item, x, y }) => <line key={`line-${item.target_id}`} x1={center.x} y1={center.y} x2={x} y2={y} className={`relationship-line ${item.direction}`} markerEnd={item.direction === 'outgoing' ? 'url(#arrow-out)' : undefined} markerStart={item.direction === 'incoming' ? 'url(#arrow-in)' : undefined} />)}
          <g className="center-node"><circle cx={center.x} cy={center.y} r="54"/><text x={center.x} y={center.y - 4}>ACME Bank</text><text className="node-subtitle" x={center.x} y={center.y + 16}>canonical</text></g>
          {positions.map(({ item, x, y }) => <g key={item.target_id} className={`graph-node kind-${item.target_kind}`} tabIndex={0} role="button" aria-label={`${item.display_name}, ${item.relationship_type.replaceAll('_', ' ')}, ${item.direction}`} onFocus={() => setFocused(item)} onBlur={() => setFocused(null)} onMouseEnter={() => setFocused(item)} onMouseLeave={() => setFocused(null)}><circle cx={x} cy={y} r="32"/><text x={x} y={y - 2}>{item.target_kind.slice(0, 3).toUpperCase()}</text><text className="node-direction" x={x} y={y + 15}>{directionIcon[item.direction]}</text><title>{item.display_name} · {item.relationship_type} · {item.direction}</title></g>)}
        </svg>
        {focused && <div className="graph-tooltip" role="status"><strong>{focused.display_name}</strong><span>{directionIcon[focused.direction]} {focused.direction} · {focused.relationship_type.replaceAll('_', ' ')}</span><span>Confidence: {focused.confidence_band}</span></div>}
      </div>
      <details className="table-alternative" open><summary>Accessible relationship table</summary><div className="table-scroll"><table><thead><tr><th>Related record</th><th>Type</th><th>Direction</th><th>Kind</th><th>Confidence</th><th>Summary</th></tr></thead><tbody>{cappedItems.map((item) => <tr key={item.target_id}><td><strong>{item.display_name}</strong><small className="mono">{item.target_id.slice(0, 8)}…</small></td><td>{item.relationship_type.replaceAll('_', ' ')}</td><td><span className="direction-cell"><span aria-hidden="true">{directionIcon[item.direction]}</span>{item.direction}</span></td><td>{item.target_kind}</td><td><ConfidenceBadge band={item.confidence_band} /></td><td>{Object.entries(item.summary).map(([key, value]) => `${key}: ${String(value)}`).join(' · ') || '—'}</td></tr>)}</tbody></table></div></details>
    </>}
  </section>
}

export function ReviewPage() {
  const { reviewId = 'review-GB-0042' } = useParams()
  const { auth, demoMode } = useAppContext()
  const result = useQuery({ queryKey: ['review', demoMode, reviewId], queryFn: () => demoMode ? demoApi.review() : api.review(auth, reviewId) })
  if (result.isLoading) return <div className="page"><LoadingState label="Loading stewardship evidence" /></div>
  if (result.isError) return <div className="page"><ErrorState error={result.error} /></div>
  if (!result.data) return null
  const review = result.data

  return <div className="page review-page">
    <PageHeader eyebrow="Stewardship review" title={`Review ${review.reviewId}`} description="Compare immutable source evidence with the candidate company. Contributions explain the score; rules and constraints govern the decision." actions={<><StatusBadge label={review.status} tone="warning" /><ConfidenceBadge band={review.confidenceBand} /></>} />
    <section className="review-summary panel"><div><span>Candidate probability</span><strong>{(review.probability * 100).toFixed(1)}%</strong><small>Review band, not search relevance</small></div><div className="threshold-track" aria-label={`Probability ${(review.probability * 100).toFixed(1)} percent; automatic assignment threshold ${review.thresholds.autoAssign * 100} percent`}><span className="reject-zone" style={{ width: `${review.thresholds.review * 100}%` }} /><span className="review-zone" style={{ left: `${review.thresholds.review * 100}%`, width: `${(review.thresholds.autoAssign - review.thresholds.review) * 100}%` }} /><span className="assign-zone" style={{ left: `${review.thresholds.autoAssign * 100}%` }} /><i style={{ left: `${review.probability * 100}%` }} /><label className="threshold-label reject">reject / new</label><label className="threshold-label review">review</label><label className="threshold-label assign">auto-assign</label></div><dl><div><dt>Reason</dt><dd>{review.reasonCode.replaceAll('_', ' ')}</dd></div><div><dt>Created</dt><dd>{formatDate(review.createdAt)}</dd></div><div><dt>Candidate version</dt><dd>v{review.candidate.entityVersion}</dd></div></dl></section>
    <EvidenceComparison review={review} />
    <section className="two-column-sections"><EvidenceChart review={review} /><GovernancePanel review={review} /></section>
  </div>
}

function EvidenceComparison({ review }: { review: StewardshipReview }) {
  const rows = Array.from(new Set([...Object.keys(review.sourceRecord.values), ...Object.keys(review.candidate.values)]))
  const evidenceByFeature = new Map(review.evidence.map((item) => [item.feature.toLowerCase(), item]))
  const outcomeFor = (label: string) => {
    const evidence = [...evidenceByFeature.entries()].find(([key]) => key.includes(label.toLowerCase().replace('registered ', '').replace('legal ', '')))?.[1]
    return evidence?.outcome ?? 'neutral'
  }
  return <section className="panel evidence-comparison"><div className="panel-heading"><div><p className="eyebrow">Side-by-side evidence</p><h2>Source record vs candidate</h2></div></div><div className="comparison-header"><div><span>Source record</span><strong>{review.sourceRecord.sourceSystem}</strong><small>{review.sourceRecord.sourceNativeKey}</small></div><div aria-hidden="true">⇄</div><div><span>Candidate company</span><strong>{review.candidate.preferredName}</strong><small>{review.candidate.companyId}</small></div></div><div className="comparison-rows">{rows.map((label) => { const outcome = outcomeFor(label); return <div className={`comparison-row ${outcome}`} key={label}><span className="comparison-label">{label}</span><div>{review.sourceRecord.values[label] ?? '—'}</div><span className="comparison-outcome" aria-label={outcome}>{outcome === 'agreement' ? '✓ Agreement' : outcome === 'contradiction' ? '⚠ Contradiction' : '• Observed'}</span><div>{review.candidate.values[label] ?? '—'}</div></div> })}</div></section>
}

function EvidenceChart({ review }: { review: StewardshipReview }) {
  return <article className="panel chart-panel viz-root"><div className="panel-heading"><div><p className="eyebrow">Diverging contribution</p><h2>Evidence weight</h2><p>Positive values support identity; negative values contradict it.</p></div></div><div className="chart-legend" aria-label="Chart legend"><span><i className="legend-line agreement" />Agreement</span><span><i className="legend-line contradiction" />Contradiction</span></div><div className="evidence-chart" aria-hidden="true"><ResponsiveContainer width="100%" height="100%"><BarChart data={review.evidence} layout="vertical" margin={{ top: 8, right: 22, bottom: 18, left: 12 }}><CartesianGrid stroke="var(--chart-grid)" horizontal={false} /><XAxis type="number" domain={[-5, 5]} tick={{ fill: 'var(--text-muted)', fontSize: 11 }} axisLine={{ stroke: 'var(--chart-axis)' }} tickLine={false} /><YAxis type="category" dataKey="feature" width={145} tick={{ fill: 'var(--text-secondary)', fontSize: 11 }} axisLine={false} tickLine={false} /><ReferenceLine x={0} stroke="var(--chart-axis)" /><Tooltip cursor={{ fill: 'var(--surface-hover)' }} contentStyle={{ background: 'var(--surface-elevated)', border: '1px solid var(--border)', borderRadius: 8, color: 'var(--text-primary)' }} formatter={(value) => [`${Number(value).toFixed(1)} weight`, 'Contribution']} /><Bar dataKey="contribution" radius={[0, 4, 4, 0]} maxBarSize={22}>{review.evidence.map((item) => <Cell key={item.feature} fill={item.contribution >= 0 ? 'var(--diverging-positive)' : 'var(--diverging-negative)'} />)}</Bar></BarChart></ResponsiveContainer></div><details className="table-alternative" open><summary>Contribution data table</summary><div className="table-scroll"><table><thead><tr><th>Feature</th><th>Outcome</th><th>Contribution</th><th>Explanation</th></tr></thead><tbody>{review.evidence.map((item) => <tr key={item.feature}><td>{item.feature}</td><td><StatusBadge label={item.outcome} tone={item.outcome === 'agreement' ? 'good' : item.outcome === 'contradiction' ? 'critical' : 'neutral'} /></td><td className="number-cell">{item.contribution > 0 ? '+' : ''}{item.contribution.toFixed(1)}</td><td>{item.explanation}</td></tr>)}</tbody></table></div></details></article>
}

function GovernancePanel({ review }: { review: StewardshipReview }) {
  return <article className="panel governance-panel"><div className="panel-heading"><div><p className="eyebrow">Decision controls</p><h2>Rules, model, and constraints</h2></div></div><dl className="definition-grid"><div><dt>Model</dt><dd>{review.modelVersion}</dd></div><div><dt>Thresholds</dt><dd>{review.thresholdVersion}</dd></div><div><dt>Auto-assign</dt><dd>≥ {(review.thresholds.autoAssign * 100).toFixed(1)}%</dd></div><div><dt>Review</dt><dd>≥ {(review.thresholds.review * 100).toFixed(0)}%</dd></div></dl><h3>Rules fired</h3><ul className="rule-list">{review.rules.map((rule) => <li key={rule.name}><div><strong>{rule.name.replaceAll('_', ' ')}</strong><span>{rule.version}</span></div><StatusBadge label={rule.outcome} tone={rule.outcome === 'forces_review' ? 'warning' : rule.outcome === 'supports' ? 'good' : 'neutral'} /></li>)}</ul><h3>Hard constraints</h3><div className="constraint-card"><StatusBadge label={review.pin.active ? 'Pinned assignment active' : 'No active pin'} tone={review.pin.active ? 'info' : 'neutral'} /><p>{review.pin.active ? `Pinned to ${review.pin.companyId}` : 'Automated resolution may assign this record if all other rules permit.'}</p></div>{review.cannotLinks.map((constraint) => <div className="constraint-card critical" key={constraint.companyId}><StatusBadge label="Cannot link" tone="critical" /><p><span className="mono">{constraint.companyId}</span><br />{constraint.reason}</p></div>)}</article>
}

const operationSchema = z.object({
  operationType: z.enum(['merge', 'split']),
  primaryCompanyId: z.string().uuid('Enter a valid company UUID.'),
  secondaryIds: z.string().min(1, 'Enter at least one company or source record UUID.'),
  reasonCode: z.string().min(3, 'Reason code is required.'),
  justification: z.string().min(12, 'Provide a specific justification of at least 12 characters.'),
})
type OperationForm = z.infer<typeof operationSchema>

export function OperationsPage() {
  const { auth, demoMode } = useAppContext()
  const [preview, setPreview] = useState<OperationPreview | null>(null)
  const [operationState, setOperationState] = useState<OperationState | null>(null)
  const [approvalReason, setApprovalReason] = useState('Evidence and version checks verified independently.')
  const { register, handleSubmit, watch, formState: { errors, isSubmitting } } = useForm<OperationForm>({ resolver: zodResolver(operationSchema), defaultValues: { operationType: 'merge', primaryCompanyId: DEMO_COMPANY_ID, secondaryIds: '018f4db8-8c6a-7ef5-9d7d-19a42ca21692', reasonCode: 'CONFIRMED_DUPLICATE', justification: 'Verified duplicate legal entity after authoritative registry review.' } })
  const operationType = watch('operationType')
  const previewMutation = useMutation({
    mutationFn: (input: OperationPreviewRequest) => demoMode ? demoApi.previewOperation(input) : api.previewOperation(auth, input),
    onSuccess: (value) => { setPreview(value); setOperationState(null) },
  })
  const requestMutation = useMutation({
    mutationFn: (value: OperationPreview) => demoMode ? demoApi.requestOperation(value, auth.requesterActorId) : api.requestOperation(auth, value),
    onSuccess: setOperationState,
  })
  const approvalMutation = useMutation({
    mutationFn: ({ decision }: { decision: 'approve' | 'reject' }) => {
      if (!operationState) throw new Error('Request the operation before approving it.')
      return demoMode ? demoApi.approveOperation(operationState, auth.approverActorId, decision) : api.approveOperation(auth, operationState.operation_id, decision, approvalReason)
    },
    onSuccess: setOperationState,
  })
  const sameActor = auth.requesterActorId.trim() === auth.approverActorId.trim()

  const onPreview = async (values: OperationForm) => {
    const ids = values.secondaryIds.split(/[\s,]+/).map((value) => value.trim()).filter(Boolean)
    const operation: Record<string, unknown> = values.operationType === 'merge'
      ? { survivor_company_id: values.primaryCompanyId, merged_company_ids: ids }
      : { source_company_id: values.primaryCompanyId, source_record_ids: ids, new_company_profile: { preferred_legal_name: 'Split company — review required', jurisdiction_code: 'GB', lifecycle_status: 'active' } }
    await previewMutation.mutateAsync({ operation_type: values.operationType, actor_id: auth.requesterActorId, reason_code: values.reasonCode, justification: values.justification, dual_control_required: true, operation })
  }

  return <div className="page operations-page"><PageHeader eyebrow="Governed stewardship" title="Preview merge or split" description="Every mutation is preview-bound, version-checked, idempotent, dual-controlled, and reversible. Previewing never changes identity state." />
    <section className="actor-separation" aria-label="Dual control actors"><div><span>Requester</span><strong>{auth.requesterActorId}</strong><small>Builds preview and requests operation</small></div><span className="separation-arrow" aria-hidden="true">→</span><div className={sameActor ? 'actor-conflict' : ''}><span>Approver</span><strong>{auth.approverActorId}</strong><small>{sameActor ? 'Must be a distinct actor' : 'Independently approves or rejects'}</small></div></section>
    {sameActor && <p className="inline-warning" role="alert"><span aria-hidden="true">!</span> Requester and approver must be distinct. Change them in the development actor & token panel.</p>}
    <section className="operation-layout"><form className="panel operation-form" onSubmit={handleSubmit(onPreview)}><div className="panel-heading"><div><p className="eyebrow">Step 1</p><h2>Operation input</h2></div></div><fieldset className="segmented-control"><legend>Operation type</legend><label><input type="radio" value="merge" {...register('operationType')} /><span>Merge companies</span></label><label><input type="radio" value="split" {...register('operationType')} /><span>Split source records</span></label></fieldset><label>{operationType === 'merge' ? 'Survivor company ID' : 'Source company ID'}<input className="mono" {...register('primaryCompanyId')} />{errors.primaryCompanyId && <span className="form-error">{errors.primaryCompanyId.message}</span>}</label><label>{operationType === 'merge' ? 'Companies merged into survivor' : 'Source records moved to new company'}<textarea className="mono" rows={3} {...register('secondaryIds')} /><small>Comma or whitespace-separated UUIDs.</small>{errors.secondaryIds && <span className="form-error">{errors.secondaryIds.message}</span>}</label><label>Reason code<input {...register('reasonCode')} />{errors.reasonCode && <span className="form-error">{errors.reasonCode.message}</span>}</label><label>Justification<textarea rows={4} {...register('justification')} />{errors.justification && <span className="form-error">{errors.justification.message}</span>}</label><button className="primary-button" type="submit" disabled={isSubmitting || previewMutation.isPending}>{previewMutation.isPending ? 'Preparing preview…' : 'Generate safe preview'}</button>{previewMutation.isError && <ErrorState error={previewMutation.error} title="Preview failed" />}</form>
      <article className="panel preview-panel"><div className="panel-heading"><div><p className="eyebrow">Step 2</p><h2>Bound preview</h2></div>{preview && <StatusBadge label="No state changed" tone="info" />}</div>{!preview ? <EmptyState title="No preview yet" description="Complete the operation input. The preview will show version bindings, affected assignments, and contradictions before a request can be made." /> : <><dl className="definition-grid"><div><dt>Operation ID</dt><dd className="mono">{preview.operation_id.slice(0, 13)}…</dd></div><div><dt>Type</dt><dd>{preview.operation_type}</dd></div><div><dt>Expires</dt><dd>{formatDate(preview.expires_at)}</dd></div><div><dt>Affected records</dt><dd>{preview.affected_source_record_ids.length}</dd></div></dl><h3>Expected entity versions</h3><ul className="version-list">{preview.expected_versions.map(([id, version]) => <li key={id}><span className="mono">{id}</span><strong>v{version}</strong></li>)}</ul><h3>Contradictions</h3>{preview.contradictions.length ? <ul className="contradiction-list">{preview.contradictions.map((item) => <li key={item.code}><span aria-hidden="true">!</span><div><strong>{item.code.replaceAll('_', ' ')}</strong><p>{item.detail}</p></div></li>)}</ul> : <p className="success-message"><span aria-hidden="true">✓</span>No blocking contradictions detected.</p>}<button className="primary-button" type="button" onClick={() => requestMutation.mutate(preview)} disabled={requestMutation.isPending || operationState !== null}>{requestMutation.isPending ? 'Requesting…' : operationState ? 'Request submitted' : `Request ${preview.operation_type}`}</button>{requestMutation.isError && <ErrorState error={requestMutation.error} title="Request failed" />}</>}</article>
    </section>
    {operationState && <section className="panel approval-panel"><div className="panel-heading"><div><p className="eyebrow">Step 3 · independent control</p><h2>Approval decision</h2></div><StatusBadge label={operationState.status} tone={operationState.status === 'approved' ? 'good' : operationState.status === 'rejected' ? 'critical' : 'warning'} /></div><div className="approval-grid"><dl><div><dt>Requested by</dt><dd>{operationState.requester_actor_id}</dd></div><div><dt>Requested at</dt><dd>{formatDate(operationState.requested_at)}</dd></div><div><dt>Approval actor</dt><dd>{auth.approverActorId}</dd></div><div><dt>Dual control</dt><dd>{operationState.dual_control_required ? 'Required' : 'Not required'}</dd></div></dl><label>Approval rationale<textarea rows={3} value={approvalReason} onChange={(event) => setApprovalReason(event.target.value)} /></label></div>{operationState.status === 'requested' && <div className="button-row"><button className="danger-button" type="button" disabled={sameActor || approvalMutation.isPending} onClick={() => approvalMutation.mutate({ decision: 'reject' })}>Reject request</button><button className="primary-button" type="button" disabled={sameActor || approvalMutation.isPending} onClick={() => approvalMutation.mutate({ decision: 'approve' })}>Approve request</button></div>}{approvalMutation.isError && <ErrorState error={approvalMutation.error} title="Approval failed" />}{operationState.status === 'approved' && <p className="success-message"><span aria-hidden="true">✓</span>Approved by {operationState.approver_actor_id}. The backend may now apply the version-bound operation.</p>}</section>}
  </div>
}

export function EvaluationPage() {
  const { auth, demoMode } = useAppContext()
  const result = useQuery({ queryKey: ['evaluation', demoMode], queryFn: () => demoMode ? demoApi.evaluation() : api.evaluation(auth), placeholderData: keepPreviousData })
  if (result.isLoading) return <div className="page"><LoadingState label="Loading evaluation report" /></div>
  if (result.isError) return <div className="page"><ErrorState error={result.error} /></div>
  if (!result.data) return null
  const report = result.data
  return <div className={`page evaluation-page viz-root ${result.isFetching ? 'is-stale' : ''}`}><PageHeader eyebrow="Measured evidence" title="Evaluation dashboard" description={`Report ${report.corpus.name}, deterministic seed ${report.corpus.seed}. Local regression evidence only.`} actions={<StatusBadge label={`Release gate: ${report.releaseGate}`} tone={report.releaseGate === 'pass' ? 'good' : 'critical'} />} />
    <div className="dashboard-filter-row"><label>Report profile<select defaultValue="ci"><option value="ci">CI · synthetic</option><option value="tiny">Tiny · browser demo</option><option value="workstation" disabled>Workstation · unavailable</option></select></label><span>Generated {formatDate(report.generatedAt)}</span><span>{report.corpus.companies.toLocaleString()} companies · {report.corpus.sourceRecords.toLocaleString()} source records</span>{result.isFetching && <StatusBadge label="Refreshing previous report" tone="info" />}</div>
    <section className="stat-grid" aria-label="Evaluation highlights">{report.stats.map((stat) => <article className={`stat-tile ${stat.status}`} key={stat.label}><span>{stat.label}</span><strong>{stat.value}</strong><small>{stat.note}</small><StatusBadge label={stat.status === 'neutral' ? 'measured' : stat.status} tone={stat.status === 'neutral' ? 'neutral' : stat.status} /></article>)}</section>
    <section className="dashboard-grid"><LatencyChart report={report} /><QualityBars report={report} /></section>
    <section className="two-column-sections"><BreakdownTable report={report} /><GateTable report={report} /></section>
    <section className="panel limitations-panel"><div className="panel-heading"><div><p className="eyebrow">Evidence boundary</p><h2>Limitations</h2></div></div><ul>{report.limitations.map((item) => <li key={item}>{item}</li>)}</ul></section>
  </div>
}

function LatencyChart({ report }: { report: EvaluationReport }) {
  return <article className="panel chart-panel"><div className="panel-heading"><div><p className="eyebrow">Single-axis latency</p><h2>Request latency by flow</h2><p>Milliseconds; lower is better. No mixed units or dual axes.</p></div></div><div className="chart-legend"><span><i className="legend-line series-1" />p50</span><span><i className="legend-line series-2" />p95</span><span><i className="legend-line series-3" />p99</span></div><div className="latency-chart" aria-hidden="true"><ResponsiveContainer width="100%" height="100%"><LineChart data={report.latency} margin={{ top: 12, right: 24, bottom: 45, left: 2 }}><CartesianGrid stroke="var(--chart-grid)" vertical={false} /><XAxis dataKey="operation" angle={-18} textAnchor="end" height={65} tick={{ fill: 'var(--text-muted)', fontSize: 11 }} axisLine={{ stroke: 'var(--chart-axis)' }} tickLine={false} /><YAxis unit=" ms" width={55} tick={{ fill: 'var(--text-muted)', fontSize: 11 }} axisLine={false} tickLine={false} /><Tooltip contentStyle={{ background: 'var(--surface-elevated)', border: '1px solid var(--border)', borderRadius: 8, color: 'var(--text-primary)' }} formatter={(value) => [`${value} ms`]} /><Line type="monotone" dataKey="p50" stroke="var(--series-1)" strokeWidth={2} dot={{ r: 4, strokeWidth: 2, stroke: 'var(--chart-surface)' }} activeDot={{ r: 7 }} /><Line type="monotone" dataKey="p95" stroke="var(--series-2)" strokeWidth={2} dot={{ r: 4, strokeWidth: 2, stroke: 'var(--chart-surface)' }} activeDot={{ r: 7 }} /><Line type="monotone" dataKey="p99" stroke="var(--series-3)" strokeWidth={2} dot={{ r: 4, strokeWidth: 2, stroke: 'var(--chart-surface)' }} activeDot={{ r: 7 }} /></LineChart></ResponsiveContainer></div><details className="table-alternative"><summary>Latency data table</summary><div className="table-scroll"><table><thead><tr><th>Operation</th><th>p50</th><th>p95</th><th>p99</th></tr></thead><tbody>{report.latency.map((row) => <tr key={row.operation}><td>{row.operation}</td><td className="number-cell">{row.p50} ms</td><td className="number-cell">{row.p95} ms</td><td className="number-cell">{row.p99} ms</td></tr>)}</tbody></table></div></details></article>
}

function QualityBars({ report }: { report: EvaluationReport }) {
  return <article className="panel quality-panel"><div className="panel-heading"><div><p className="eyebrow">Quality gates</p><h2>Measured quality</h2><p>Each bar uses one magnitude hue; target is a labeled marker.</p></div></div><div className="quality-bars">{report.quality.map((item) => { const scale = item.unit === '%' ? 100 : 1; const valueWidth = Math.min(100, item.value / scale * 100); const targetLeft = Math.min(100, item.target / scale * 100); return <div className="quality-row" key={item.metric}><div><strong>{item.metric}</strong><span>{item.value}{item.unit === '%' ? '%' : ''}</span></div><div className="quality-track" role="img" aria-label={`${item.metric}: ${item.value}${item.unit === '%' ? ' percent' : ''}, target ${item.target}${item.unit === '%' ? ' percent' : ''}`}><span style={{ width: `${valueWidth}%` }} /><i style={{ left: `${targetLeft}%` }} /><em style={{ left: `${Math.min(88, targetLeft)}%` }}>target</em></div></div> })}</div><div className="table-scroll"><table><thead><tr><th>Metric</th><th>Measured</th><th>Target</th><th>Result</th></tr></thead><tbody>{report.quality.map((item) => <tr key={item.metric}><td>{item.metric}</td><td className="number-cell">{item.value}{item.unit === '%' ? '%' : ''}</td><td className="number-cell">{item.target}{item.unit === '%' ? '%' : ''}</td><td><StatusBadge label={item.value >= item.target ? 'passes' : 'below target'} tone={item.value >= item.target ? 'good' : 'critical'} /></td></tr>)}</tbody></table></div></article>
}

function BreakdownTable({ report }: { report: EvaluationReport }) {
  return <article className="panel"><div className="panel-heading"><div><p className="eyebrow">Cohort inspection</p><h2>Quality breakdown</h2></div></div><div className="table-scroll"><table><thead><tr><th>Cohort</th><th>Precision</th><th>Recall</th><th>Review yield</th><th>n</th></tr></thead><tbody>{report.breakdown.map((row) => <tr key={row.cohort}><td>{row.cohort}</td><td className="number-cell">{row.precision.toFixed(2)}%</td><td className="number-cell">{row.recall.toFixed(2)}%</td><td className="number-cell">{row.reviewYield.toFixed(1)}%</td><td className="number-cell">{row.count.toLocaleString()}</td></tr>)}</tbody></table></div></article>
}

function GateTable({ report }: { report: EvaluationReport }) {
  return <article className="panel"><div className="panel-heading"><div><p className="eyebrow">Safety invariants</p><h2>Release gates</h2></div></div><div className="table-scroll"><table><thead><tr><th>Gate</th><th>Observed</th><th>Required</th><th>Status</th></tr></thead><tbody>{report.gateChecks.map((row) => <tr key={row.gate}><td>{row.gate}</td><td className="number-cell">{row.observed}</td><td className="number-cell">{row.required}</td><td><StatusBadge label={row.passed ? 'pass' : 'fail'} tone={row.passed ? 'good' : 'critical'} /></td></tr>)}</tbody></table></div></article>
}
