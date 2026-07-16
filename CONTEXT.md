# Company Identity Resolution

This context establishes governed identity for companies while preserving source observations, evidence, and reversible decisions. One CanonicalCompany represents exactly one legal entity.

## Language

**CanonicalCompany**:
A stable identity for one legal entity, identified by an immutable company ID with a versioned profile and membership.
_Avoid_: Golden record, company cluster, organization

**CompanyVersion**:
An immutable snapshot of a CanonicalCompany profile at one entity version.
_Avoid_: Current company row

**SourceRecord**:
An immutable observation received from a source system; a changed payload is a new SourceRecord version.
_Avoid_: Company, mutable source row

**RawArchive**:
The immutable retained bytes underlying a SourceRecord, addressed by content and residency partition.
_Avoid_: Mutable object store, normalized record

**NormalizedAttribute**:
A versioned derived representation of one SourceRecord field that retains its raw-field provenance and warnings.
_Avoid_: Canonical value, overwritten source value

**Assignment**:
A time-bounded statement that a SourceRecord belongs to one CanonicalCompany.
_Avoid_: Link, permanent membership

**CandidateBlock**:
A bounded deterministic lookup key that brings possible CanonicalCompanies forward for comparison without asserting identity.
_Avoid_: Match, automatic merge

**StewardReview**:
A governed queue item for identity evidence that cannot be applied automatically.
_Avoid_: Manual database edit, unresolved search result

**ResolutionDecision**:
An immutable conclusion to assign, create, review, reject, merge, split, pin, unpin, or reverse identity state.
_Avoid_: Match result, search result

**IdentityEvidence**:
A versioned agreement, comparison, or contradiction used to support a ResolutionDecision.
_Avoid_: Search score

**Relationship**:
A non-identity connection between distinct companies or between a company and a related record; it never implies that the endpoints are the same legal entity.
_Avoid_: Match, assignment

**Constraint**:
A cannot-link or pinned assignment that automated resolution must honor.
_Avoid_: Hint, preference

**StewardshipOperation**:
A previewed, version-bound, idempotent, approvable, and reversible command that changes governed identity state.
_Avoid_: Direct database edit

**Projection**:
A rebuildable read representation derived from authoritative identity state and carrying its source version.
_Avoid_: Source of truth, canonical store
