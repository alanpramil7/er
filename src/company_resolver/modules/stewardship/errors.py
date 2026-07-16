from company_resolver.domain.errors import DomainError


class StewardshipError(DomainError):
    """Base class for governed identity-operation failures."""


class InvalidPreviewToken(StewardshipError):
    """A preview token is malformed, forged, or bound to another actor."""


class PreviewExpired(StewardshipError):
    """A preview can no longer be requested or applied."""


class PreviewConflict(StewardshipError):
    """Identity state changed after the preview was calculated."""


class OperationNotFound(StewardshipError):
    """The requested stewardship operation does not exist."""


class OperationStateConflict(StewardshipError):
    """The operation is not in a state that permits the requested transition."""


class ContradictionConflict(StewardshipError):
    """Hard identity contradictions prohibit the requested operation."""
