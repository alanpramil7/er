export type ThemeMode = 'light' | 'dark'

export interface AuthContextValue {
  actorId: string
  token: string
  purposeCode: string
  caseId: string
  requesterActorId: string
  approverActorId: string
}

export interface SearchRequest {
  query: string
  limit: number
}

export interface ParsedQuery {
  terms: string[]
  filters: Array<{ field: string; value: string; excluded: boolean }>
}

export interface SearchResult {
  companyId: string
  preferredName: string
  jurisdiction: string
  legalForm: string
  status: string
  matchedFields: Array<{ field: string; value: string; highlight?: string }>
  searchRelevance: number
  resolutionConfidenceBand: 'exact' | 'high' | 'medium' | 'low' | string
  entityVersion: number
  updatedAt: string
}

export interface SearchResponse {
  items: SearchResult[]
  total: number
  tookMs: number
  parsed: ParsedQuery
  projectionFreshnessSeconds: number
}

export interface NameValue {
  name_type: string
  raw_name: string
  normalized_name: string
  preferred: boolean
  language_code: string | null
  script_code: string | null
}

export interface IdentifierValue {
  identifier_type: string
  raw_value: string
  normalized_value: string
  authority: string | null
  jurisdiction_code: string | null
  verification_status: string
  authoritative: boolean
}

export interface CompanyProfile {
  company_id: string
  entity_version: number
  preferred_name: string
  jurisdiction: string | null
  legal_form: string | null
  status: string
  residency_partition: string
  security_classification: string
  resolution_confidence: { band: string }
  names: NameValue[]
  identifiers: IdentifierValue[]
  domains: string[]
  addresses: string[]
  updated_at: string
  projection_version?: number
  projection_updated_at?: string
}

export interface SourceRecord {
  source_record_id: string
  source_system: string
  source_native_key: string
  source_version: string
  assignment_status: string
  ingested_at: string
  raw_archive_uri?: string
}

export interface DecisionHistoryItem {
  decision_id: string
  decision: string
  confidence_band: string
  decision_origin: string
  ruleset_version: string
  model_version: string | null
  threshold_version: string
  reason_code: string
  created_at: string
}

export interface RelationshipItem {
  target_kind: string
  target_id: string
  relationship_type: string
  direction: 'outgoing' | 'incoming' | 'related'
  display_name: string
  confidence_band: string
  summary: Record<string, unknown>
  sort_key: string
}

export interface RelationshipPage {
  items: RelationshipItem[]
  next_cursor: string | null
  depth: 1
}

export interface EvidenceContribution {
  feature: string
  sourceValue: string
  candidateValue: string
  outcome: 'agreement' | 'contradiction' | 'neutral'
  contribution: number
  explanation: string
}

export interface StewardshipReview {
  reviewId: string
  status: string
  reasonCode: string
  sourceRecord: {
    id: string
    sourceSystem: string
    sourceNativeKey: string
    values: Record<string, string>
  }
  candidate: {
    companyId: string
    preferredName: string
    entityVersion: number
    values: Record<string, string>
  }
  probability: number
  confidenceBand: string
  evidence: EvidenceContribution[]
  rules: Array<{ name: string; version: string; outcome: string }>
  modelVersion: string
  thresholdVersion: string
  thresholds: { autoAssign: number; review: number; reject: number }
  pin: { active: boolean; companyId?: string }
  cannotLinks: Array<{ companyId: string; reason: string }>
  createdAt: string
}

export type OperationKind = 'merge' | 'split'

export interface OperationPreviewRequest {
  operation_type: OperationKind
  actor_id: string
  reason_code: string
  justification: string
  dual_control_required: boolean
  operation: Record<string, unknown>
}

export interface OperationPreview {
  operation_id: string
  operation_type: OperationKind
  expected_versions: Array<[string, number]>
  affected_source_record_ids: string[]
  contradictions: Array<{ code: string; detail: string }>
  expires_at: string
  preview_token: string
}

export interface OperationState {
  operation_id: string
  operation_type: OperationKind
  status: 'previewed' | 'requested' | 'approved' | 'rejected' | 'applied'
  requester_actor_id: string
  approver_actor_id?: string
  dual_control_required: boolean
  requested_at?: string
}

export interface EvaluationReport {
  generatedAt: string
  corpus: { name: string; seed: number; companies: number; sourceRecords: number }
  releaseGate: 'pass' | 'fail'
  stats: Array<{ label: string; value: string; note: string; status: 'good' | 'warning' | 'critical' | 'neutral' }>
  latency: Array<{ operation: string; p50: number; p95: number; p99: number }>
  quality: Array<{ metric: string; value: number; target: number; unit: '%' | 'score' }>
  breakdown: Array<{ cohort: string; precision: number; recall: number; reviewYield: number; count: number }>
  gateChecks: Array<{ gate: string; observed: string; required: string; passed: boolean }>
  limitations: string[]
}

export class ApiError extends Error {
  status: number
  code?: string
  traceId?: string

  constructor(message: string, status: number, code?: string, traceId?: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.traceId = traceId
  }
}

function headers(auth: AuthContextValue, includeJson = false): HeadersInit {
  return {
    ...(includeJson ? { 'Content-Type': 'application/json' } : {}),
    Authorization: `Bearer ${auth.token}`,
    'X-Purpose-Code': auth.purposeCode,
    ...(auth.caseId ? { 'X-Case-Id': auth.caseId } : {}),
    'X-Actor-Id': auth.actorId,
  }
}

async function requestJson<T>(path: string, auth: AuthContextValue, init: RequestInit = {}): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: {
      ...headers(auth, init.body !== undefined),
      ...init.headers,
    },
  })

  if (!response.ok) {
    const payload = (await response.json().catch(() => null)) as { detail?: string; code?: string } | null
    throw new ApiError(
      payload?.detail ?? `Request failed with status ${response.status}`,
      response.status,
      payload?.code,
      response.headers.get('X-Trace-Id') ?? undefined,
    )
  }

  return (await response.json()) as T
}

function parseQuery(query: string): ParsedQuery {
  const filters: ParsedQuery['filters'] = []
  const terms: string[] = []
  const pattern = /(-?)([a-z_]+):(?:"([^"]+)"|(\S+))|"([^"]+)"|(\S+)/gi
  for (const match of query.matchAll(pattern)) {
    if (match[2]) {
      filters.push({ field: match[2], value: match[3] ?? match[4], excluded: match[1] === '-' })
    } else {
      terms.push(match[5] ?? match[6])
    }
  }
  return { terms, filters }
}

function normalizeSearchResponse(payload: unknown, request: SearchRequest): SearchResponse {
  const object = payload as Record<string, unknown>
  const rawItems = (object.items ?? object.results ?? []) as Array<Record<string, unknown>>
  return {
    items: rawItems.map((item) => ({
      companyId: String(item.company_id ?? item.companyId ?? ''),
      preferredName: String(item.preferred_name ?? item.preferredName ?? 'Unnamed company'),
      jurisdiction: String(item.jurisdiction ?? item.jurisdiction_code ?? '—'),
      legalForm: String(item.legal_form ?? item.legalForm ?? '—'),
      status: String(item.status ?? item.lifecycle_status ?? 'unknown'),
      matchedFields: ((item.matched_fields ?? item.matchedFields ?? []) as Array<Record<string, unknown>>).map((field) => ({
        field: String(field.field ?? field.name ?? 'field'),
        value: String(field.value ?? ''),
        highlight: field.highlight ? String(field.highlight) : undefined,
      })),
      searchRelevance: Number(item.search_relevance ?? item.searchRelevance ?? item.score ?? 0),
      resolutionConfidenceBand: String(
        item.resolution_confidence_band ??
          (item.resolution_confidence as Record<string, unknown> | undefined)?.band ??
          item.resolutionConfidenceBand ??
          'unknown',
      ),
      entityVersion: Number(item.entity_version ?? item.entityVersion ?? 0),
      updatedAt: String(item.updated_at ?? item.updatedAt ?? new Date(0).toISOString()),
    })),
    total: Number(object.total ?? rawItems.length),
    tookMs: Number(object.took_ms ?? object.tookMs ?? 0),
    parsed: (object.parsed as ParsedQuery | undefined) ?? parseQuery(request.query),
    projectionFreshnessSeconds: Number(object.projection_freshness_seconds ?? object.projectionFreshnessSeconds ?? 0),
  }
}

export const api = {
  async search(auth: AuthContextValue, input: SearchRequest): Promise<SearchResponse> {
    const payload = await requestJson<unknown>('/v1/companies:search', auth, {
      method: 'POST',
      body: JSON.stringify({ query: input.query, limit: input.limit }),
    })
    return normalizeSearchResponse(payload, input)
  },

  profile(auth: AuthContextValue, companyId: string) {
    return requestJson<CompanyProfile>(`/v1/companies/${encodeURIComponent(companyId)}`, auth)
  },

  sourceRecords(auth: AuthContextValue, companyId: string) {
    return requestJson<{ items: SourceRecord[]; next_cursor: string | null }>(
      `/v1/companies/${encodeURIComponent(companyId)}/source-records?limit=100`,
      auth,
    )
  },

  decisionHistory(auth: AuthContextValue, companyId: string) {
    return requestJson<{ items: DecisionHistoryItem[] }>(
      `/v1/companies/${encodeURIComponent(companyId)}/decision-history?limit=200`,
      auth,
    )
  },

  relationships(auth: AuthContextValue, companyId: string, relationshipTypes: string[] = []) {
    const params = new URLSearchParams({ depth: '1', limit: '25' })
    if (relationshipTypes.length) params.set('relationship_type', relationshipTypes.join(','))
    return requestJson<RelationshipPage>(
      `/v1/companies/${encodeURIComponent(companyId)}/relationships?${params.toString()}`,
      auth,
    )
  },

  review(auth: AuthContextValue, reviewId: string) {
    return requestJson<StewardshipReview>(`/v1/stewardship/reviews/${encodeURIComponent(reviewId)}`, auth)
  },

  previewOperation(auth: AuthContextValue, input: OperationPreviewRequest) {
    return requestJson<OperationPreview>('/v1/stewardship/operations:preview', auth, {
      method: 'POST',
      body: JSON.stringify(input),
    })
  },

  requestOperation(auth: AuthContextValue, preview: OperationPreview) {
    return requestJson<OperationState>('/v1/stewardship/operations:request', auth, {
      method: 'POST',
      body: JSON.stringify({
        actor_id: auth.requesterActorId,
        preview_token: preview.preview_token,
        idempotency_key: `web-${preview.operation_id}`,
        requested_at: new Date().toISOString(),
      }),
    })
  },

  approveOperation(auth: AuthContextValue, operationId: string, decision: 'approve' | 'reject', reason: string) {
    return requestJson<OperationState>(
      `/v1/stewardship/operations/${encodeURIComponent(operationId)}:approve`,
      auth,
      {
        method: 'POST',
        body: JSON.stringify({
          actor_id: auth.approverActorId,
          decision,
          reason,
          decided_at: new Date().toISOString(),
        }),
      },
    )
  },

  evaluation(auth: AuthContextValue) {
    return requestJson<EvaluationReport>('/v1/evaluation/report', auth)
  },
}

export { parseQuery }
