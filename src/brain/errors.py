"""Exit codes: 1 user error, 2 refused by a hard rule (PRD section 9)."""


class BrainError(Exception):
    exit_code = 1


class UserError(BrainError):
    exit_code = 1


class ValidationError(BrainError, ValueError):
    exit_code = 1


class RuleRefused(BrainError):
    exit_code = 2


class StateError(RuleRefused):
    """A write was attempted while the project is onboarding or paused (R9)."""


class EmbedderUnavailable(BrainError):
    """The configured embedder (a local Ollama) cannot be reached right now. Callers degrade; they do not fail."""


class SecretRejected(RuleRefused):
    """A note was mostly secret material and was refused (section 12)."""
