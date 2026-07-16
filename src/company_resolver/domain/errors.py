class DomainError(Exception):
    """Base class for failures expressed at a domain seam."""


class DomainValidationError(DomainError, ValueError):
    """A proposed immutable domain value violates domain rules."""


class CanonicalStoreError(DomainError):
    """Base class for canonical-store failures."""


class ExpectedVersionConflict(CanonicalStoreError):
    """The requested entity version is no longer current."""


class IdempotencyConflict(CanonicalStoreError):
    """An idempotency key was reused for a different request."""


class InvariantViolation(CanonicalStoreError):
    """A database-enforced identity invariant rejected a mutation."""


class CompanyNotFound(CanonicalStoreError):
    """The requested canonical company does not exist."""


class SourceRecordNotFound(CanonicalStoreError):
    """The requested source record does not exist."""


class ApprovalConflict(CanonicalStoreError):
    """An operation approval violates dual-control policy."""
