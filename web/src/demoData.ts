import type {
  CompanyProfile,
  DecisionHistoryItem,
  EvaluationReport,
  OperationPreview,
  OperationPreviewRequest,
  OperationState,
  RelationshipPage,
  SearchRequest,
  SearchResponse,
  SourceRecord,
  StewardshipReview,
} from './api'
import { parseQuery } from './api'

export const DEMO_COMPANY_ID = '018f4db8-8c6a-7ef5-9d7d-19a42ca21691'
export const DEMO_REVIEW_ID = 'review-GB-0042'

const baseResults: SearchResponse['items'] = [
  {
    companyId: DEMO_COMPANY_ID,
    preferredName: 'ACME Bank plc',
    jurisdiction: 'GB',
    legalForm: 'PLC',
    status: 'active',
    matchedFields: [
      { field: 'legal name', value: 'ACME Bank plc', highlight: 'ACME Bank' },
      { field: 'registration ID', value: '01234567' },
      { field: 'domain', value: 'acmebank.co.uk' },
    ],
    searchRelevance: 0.982,
    resolutionConfidenceBand: 'exact',
    entityVersion: 18,
    updatedAt: '2026-07-16T21:42:00Z',
  },
  {
    companyId: '018f4db8-8c6a-7ef5-9d7d-19a42ca21692',
    preferredName: 'ACME Banking Services Ltd',
    jurisdiction: 'GB',
    legalForm: 'LTD',
    status: 'active',
    matchedFields: [
      { field: 'trading name', value: 'Acme Bank Services', highlight: 'Acme Bank' },
      { field: 'locality', value: 'London' },
    ],
    searchRelevance: 0.814,
    resolutionConfidenceBand: 'high',
    entityVersion: 7,
    updatedAt: '2026-07-16T21:38:00Z',
  },
  {
    companyId: '018f4db8-8c6a-7ef5-9d7d-19a42ca21693',
    preferredName: 'Acme Bank International S.A.',
    jurisdiction: 'LU',
    legalForm: 'SA',
    status: 'active',
    matchedFields: [
      { field: 'legal name', value: 'Acme Bank International S.A.', highlight: 'Acme Bank' },
      { field: 'alias', value: 'ABI Europe' },
    ],
    searchRelevance: 0.671,
    resolutionConfidenceBand: 'medium',
    entityVersion: 11,
    updatedAt: '2026-07-16T20:14:00Z',
  },
]

const profile: CompanyProfile = {
  company_id: DEMO_COMPANY_ID,
  entity_version: 18,
  preferred_name: 'ACME Bank plc',
  jurisdiction: 'GB',
  legal_form: 'PLC',
  status: 'active',
  residency_partition: 'UK',
  security_classification: 'INTERNAL',
  resolution_confidence: { band: 'exact' },
  names: [
    {
      name_type: 'legal',
      raw_name: 'ACME BANK PUBLIC LIMITED COMPANY',
      normalized_name: 'acme bank plc',
      preferred: true,
      language_code: 'en',
      script_code: 'Latn',
    },
    {
      name_type: 'trading',
      raw_name: 'Acme Bank',
      normalized_name: 'acme bank',
      preferred: false,
      language_code: 'en',
      script_code: 'Latn',
    },
    {
      name_type: 'previous',
      raw_name: 'Acme Commercial Bank Limited',
      normalized_name: 'acme commercial bank ltd',
      preferred: false,
      language_code: 'en',
      script_code: 'Latn',
    },
  ],
  identifiers: [
    {
      identifier_type: 'company_registration',
      raw_value: '01234567',
      normalized_value: '01234567',
      authority: 'Companies House',
      jurisdiction_code: 'GB',
      verification_status: 'verified',
      authoritative: true,
    },
    {
      identifier_type: 'LEI',
      raw_value: '5493001KJTIIGC8Y1R12',
      normalized_value: '5493001KJTIIGC8Y1R12',
      authority: 'GLEIF',
      jurisdiction_code: null,
      verification_status: 'verified',
      authoritative: true,
    },
  ],
  domains: ['acmebank.co.uk', 'acme.com'],
  addresses: ['1 Threadneedle Street, London EC2R 8AH, United Kingdom'],
  updated_at: '2026-07-16T21:42:00Z',
  projection_version: 18,
  projection_updated_at: '2026-07-16T21:42:04Z',
}

const sourceRecords: SourceRecord[] = [
  {
    source_record_id: '2bd05ed4-a0fd-4ce5-9ac1-51e1a4ec24aa',
    source_system: 'companies_house',
    source_native_key: 'GB-01234567',
    source_version: '2026-07-16.1',
    assignment_status: 'assigned',
    ingested_at: '2026-07-16T21:40:03Z',
    raw_archive_uri: 's3://raw/UK/companies-house/GB-01234567/sha256:58a…',
  },
  {
    source_record_id: '798e2bf0-96c5-40bc-af49-4a3ab5a58639',
    source_system: 'kyc_master',
    source_native_key: 'KYC-991827',
    source_version: '42',
    assignment_status: 'pinned',
    ingested_at: '2026-07-16T20:03:18Z',
    raw_archive_uri: 's3://raw/UK/kyc/KYC-991827/sha256:c14…',
  },
  {
    source_record_id: 'ef4efc48-e966-4bd7-9980-7ab8a123431c',
    source_system: 'gleif',
    source_native_key: '5493001KJTIIGC8Y1R12',
    source_version: '2026-07-15',
    assignment_status: 'assigned',
    ingested_at: '2026-07-16T02:12:45Z',
    raw_archive_uri: 's3://raw/EU/gleif/5493001KJTIIGC8Y1R12/sha256:8df…',
  },
]

const decisions: DecisionHistoryItem[] = [
  {
    decision_id: 'c311f532-f7cf-4819-abfc-297d6b1f4c31',
    decision: 'pin',
    confidence_band: 'steward',
    decision_origin: 'steward',
    ruleset_version: 'rules-2026.07.2',
    model_version: 'splink-company-v14',
    threshold_version: 'thresholds-2026.07',
    reason_code: 'VERIFIED_KYC_OWNER',
    created_at: '2026-07-16T20:05:00Z',
  },
  {
    decision_id: '18a75202-09fd-467d-8fc7-b4eb555ed1d8',
    decision: 'assign',
    confidence_band: 'exact',
    decision_origin: 'automatic',
    ruleset_version: 'rules-2026.07.2',
    model_version: null,
    threshold_version: 'thresholds-2026.07',
    reason_code: 'VERIFIED_REGISTRATION_ID',
    created_at: '2026-07-16T18:11:00Z',
  },
  {
    decision_id: '7ff93915-cf1e-4fa6-9b0d-aa43658ea61e',
    decision: 'create',
    confidence_band: 'new_entity',
    decision_origin: 'automatic',
    ruleset_version: 'rules-2026.06.4',
    model_version: 'splink-company-v13',
    threshold_version: 'thresholds-2026.06',
    reason_code: 'NO_VIABLE_CANDIDATE',
    created_at: '2026-06-03T09:14:00Z',
  },
]

const relationships: RelationshipPage = {
  depth: 1,
  next_cursor: null,
  items: [
    ['company', 'a1', 'parent_of', 'outgoing', 'ACME Banking Services Ltd', 'verified', { ownership: '100%' }],
    ['company', 'a2', 'subsidiary_of', 'incoming', 'ACME Holdings Group plc', 'verified', { ownership: '76%' }],
    ['account', 'a3', 'owns_account', 'outgoing', 'Operating account • 8841', 'exact', { currency: 'GBP' }],
    ['account', 'a4', 'owns_account', 'outgoing', 'Settlement account • 3017', 'exact', { currency: 'EUR' }],
    ['person', 'a5', 'beneficial_owner', 'incoming', 'Alex Morgan', 'high', { ownership: '18%' }],
    ['case', 'a6', 'subject_of', 'incoming', 'Periodic KYC review', 'exact', { status: 'open' }],
    ['document', 'a7', 'mentioned_in', 'incoming', '2025 annual report', 'high', { pages: 148 }],
    ['company', 'a8', 'shares_address', 'related', 'ACME Markets LLP', 'medium', { since: '2023' }],
  ].map(([target_kind, shortId, relationship_type, direction, display_name, confidence_band, summary], index) => ({
    target_kind: String(target_kind),
    target_id: `00000000-0000-4000-8000-0000000000${String(index + 1).padStart(2, '0')}`,
    relationship_type: String(relationship_type),
    direction: direction as 'incoming' | 'outgoing' | 'related',
    display_name: String(display_name),
    confidence_band: String(confidence_band),
    summary: summary as Record<string, unknown>,
    sort_key: `${target_kind}:${shortId}`,
  })),
}

const review: StewardshipReview = {
  reviewId: DEMO_REVIEW_ID,
  status: 'open',
  reasonCode: 'AMBIGUOUS_NAME_AND_ADDRESS',
  sourceRecord: {
    id: '6d83f34c-fccd-43f5-8fb9-47b38c0f27e8',
    sourceSystem: 'payments_party_master',
    sourceNativeKey: 'PPM-4830191',
    values: {
      'Legal name': 'ACME BANK LTD',
      'Registration ID': '01234567',
      Country: 'GB',
      Address: '1 Threadneedle St, London EC2R',
      Domain: 'payments.acmebank.co.uk',
      Phone: '+44 20 7946 0912',
    },
  },
  candidate: {
    companyId: DEMO_COMPANY_ID,
    preferredName: 'ACME Bank plc',
    entityVersion: 18,
    values: {
      'Legal name': 'ACME BANK PUBLIC LIMITED COMPANY',
      'Registration ID': '01234567',
      Country: 'GB',
      Address: '1 Threadneedle Street, London EC2R 8AH',
      Domain: 'acmebank.co.uk',
      Phone: '+44 20 7946 0000',
    },
  },
  probability: 0.934,
  confidenceBand: 'review',
  evidence: [
    { feature: 'Verified registration ID', sourceValue: '01234567', candidateValue: '01234567', outcome: 'agreement', contribution: 4.8, explanation: 'Exact, verified same-authority identifier.' },
    { feature: 'Country', sourceValue: 'GB', candidateValue: 'GB', outcome: 'agreement', contribution: 1.4, explanation: 'Exact jurisdiction agreement.' },
    { feature: 'Normalized legal name', sourceValue: 'acme bank ltd', candidateValue: 'acme bank plc', outcome: 'agreement', contribution: 1.1, explanation: 'High token similarity after legal-form normalization.' },
    { feature: 'Registered address', sourceValue: '1 threadneedle st london ec2r', candidateValue: '1 threadneedle street london ec2r 8ah', outcome: 'agreement', contribution: 0.9, explanation: 'Street and postal-prefix agreement.' },
    { feature: 'Domain', sourceValue: 'payments.acmebank.co.uk', candidateValue: 'acmebank.co.uk', outcome: 'agreement', contribution: 0.7, explanation: 'Registrable domain agreement.' },
    { feature: 'Legal form', sourceValue: 'LTD', candidateValue: 'PLC', outcome: 'contradiction', contribution: -1.9, explanation: 'Conflicting legal-form observations require review.' },
    { feature: 'Phone', sourceValue: '+44 20 7946 0912', candidateValue: '+44 20 7946 0000', outcome: 'contradiction', contribution: -0.5, explanation: 'Same exchange, differing subscriber number.' },
  ],
  rules: [
    { name: 'verified-id-exact', version: 'rules-2026.07.2', outcome: 'supports' },
    { name: 'legal-form-conflict', version: 'rules-2026.07.2', outcome: 'forces_review' },
    { name: 'fuzzy-only-auto-merge-prohibition', version: 'rules-2026.07.2', outcome: 'not_applicable' },
  ],
  modelVersion: 'splink-company-v14',
  thresholdVersion: 'thresholds-2026.07',
  thresholds: { autoAssign: 0.985, review: 0.72, reject: 0.25 },
  pin: { active: false },
  cannotLinks: [{ companyId: '018f4db8-8c6a-7ef5-9d7d-19a42ca21999', reason: 'Confirmed distinct legal entity' }],
  createdAt: '2026-07-16T21:27:14Z',
}

const evaluation: EvaluationReport = {
  generatedAt: '2026-07-16T22:00:00Z',
  corpus: { name: 'synthetic-ci-v7', seed: 77142, companies: 10000, sourceRecords: 38420 },
  releaseGate: 'pass',
  stats: [
    { label: 'Exact identifier success', value: '100%', note: '10,000 / 10,000', status: 'good' },
    { label: 'Auto-assign precision', value: '99.94%', note: 'Target ≥ 99.9%', status: 'good' },
    { label: 'Candidate recall', value: '99.7%', note: 'Target ≥ 99%', status: 'good' },
    { label: 'Search p95', value: '68 ms', note: 'Tiny local profile', status: 'neutral' },
  ],
  latency: [
    { operation: 'Canonical ID', p50: 12, p95: 24, p99: 39 },
    { operation: 'Legal name', p50: 31, p95: 68, p99: 92 },
    { operation: 'Typo', p50: 44, p95: 83, p99: 118 },
    { operation: 'Profile + relations', p50: 39, p95: 77, p99: 106 },
  ],
  quality: [
    { metric: 'Precision', value: 99.94, target: 99.9, unit: '%' },
    { metric: 'Candidate recall', value: 99.7, target: 99, unit: '%' },
    { metric: 'Recall@5', value: 98.9, target: 98, unit: '%' },
    { metric: 'NDCG@10', value: 0.964, target: 0.95, unit: 'score' },
  ],
  breakdown: [
    { cohort: 'GB · registry', precision: 99.96, recall: 99.82, reviewYield: 71.2, count: 12400 },
    { cohort: 'DE · registry', precision: 99.91, recall: 99.61, reviewYield: 68.4, count: 8820 },
    { cohort: 'Latin transliteration', precision: 99.93, recall: 99.12, reviewYield: 64.8, count: 6190 },
    { cohort: 'Sparse records', precision: 99.90, recall: 98.77, reviewYield: 52.3, count: 4870 },
  ],
  gateChecks: [
    { gate: 'Conflicting verified IDs auto-merged', observed: '0', required: '0', passed: true },
    { gate: 'Fuzzy-name-only auto-merges', observed: '0', required: '0', passed: true },
    { gate: 'Cannot-link violations', observed: '0', required: '0', passed: true },
    { gate: 'Projection mismatches after rebuild', observed: '0', required: '0', passed: true },
  ],
  limitations: [
    'Synthetic oracle labels are regression evidence, not independently adjudicated bank truth.',
    'Local tiny-profile latency does not prove the 10M–500M production capacity target.',
    'Production HA/DR, KMS integration, and regulatory controls were not exercised by this report.',
  ],
}

const wait = <T>(value: T, delay = 180): Promise<T> => new Promise((resolve) => window.setTimeout(() => resolve(structuredClone(value)), delay))

export const demoApi = {
  search(input: SearchRequest): Promise<SearchResponse> {
    const query = input.query.toLowerCase()
    const items = query.includes('zero-result') || query.includes('zzzz')
      ? []
      : baseResults.filter((item) => !query.includes('country:lu') || item.jurisdiction === 'LU').slice(0, input.limit)
    return wait({
      items,
      total: items.length,
      tookMs: 43,
      parsed: parseQuery(input.query),
      projectionFreshnessSeconds: 4,
    }, 320)
  },
  profile: () => wait(profile),
  sourceRecords: () => wait({ items: sourceRecords, next_cursor: null }),
  decisionHistory: () => wait({ items: decisions }),
  relationships: (types: string[] = []) => wait({
    ...relationships,
    items: types.length ? relationships.items.filter((item) => types.includes(item.relationship_type)) : relationships.items,
  }),
  review: () => wait(review),
  previewOperation(input: OperationPreviewRequest): Promise<OperationPreview> {
    const mergeIds = (input.operation.merged_company_ids as string[] | undefined) ?? []
    const sourceIds = (input.operation.source_record_ids as string[] | undefined) ?? []
    return wait({
      operation_id: '4e38cfdd-f826-4dd0-ac4a-c62f92257aa4',
      operation_type: input.operation_type,
      expected_versions: input.operation_type === 'merge'
        ? [[String(input.operation.survivor_company_id), 18], ...mergeIds.map((id) => [id, 7] as [string, number])]
        : [[String(input.operation.source_company_id), 18]],
      affected_source_record_ids: input.operation_type === 'split' ? sourceIds : sourceRecords.map((record) => record.source_record_id),
      contradictions: input.operation_type === 'merge'
        ? [{ code: 'LEGAL_FORM_DIFFERENCE', detail: 'PLC and LTD legal forms differ; verify this is a duplicate, not a subsidiary.' }]
        : [],
      expires_at: '2026-07-17T00:00:00Z',
      preview_token: 'demo.preview.bound-token.4e38cfdd',
    })
  },
  requestOperation(preview: OperationPreview, requester: string): Promise<OperationState> {
    return wait({
      operation_id: preview.operation_id,
      operation_type: preview.operation_type,
      status: 'requested',
      requester_actor_id: requester,
      dual_control_required: true,
      requested_at: '2026-07-16T22:14:00Z',
    })
  },
  approveOperation(state: OperationState, approver: string, decision: 'approve' | 'reject'): Promise<OperationState> {
    return wait({ ...state, status: decision === 'approve' ? 'approved' : 'rejected', approver_actor_id: approver })
  },
  evaluation: () => wait(evaluation),
}
