class MalformedExtractionError(Exception):
    """Raised when the LLM's tool-use output doesn't parse into ExtractedClaim."""


class LLMCallError(Exception):
    """Raised when the LLM call itself fails (timeout, API error, connection error)."""
