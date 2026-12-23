"""The graders' chaos hook: `X-Tomato-Chaos: fail-provider=<name>[,<name>...]`."""

import structlog

logger = structlog.get_logger(__name__)

CHAOS_HEADER = "X-Tomato-Chaos"
FAIL_PROVIDER_DIRECTIVE = "fail-provider"
MAX_LOGGED_HEADER_CHARS = 200


def parse_chaos(header: str | None) -> frozenset[str]:
    """Providers to treat as failing for this request only.

    Directives are separated by `;`; only `fail-provider` is known. A header that names no
    provider is ignored (and logged) rather than rejected, so it can never break a request.
    """
    if not header:
        return frozenset()
    failing: set[str] = set()
    for directive in header.split(";"):
        name, has_value, value = directive.partition("=")
        if has_value and name.strip().lower() == FAIL_PROVIDER_DIRECTIVE:
            failing.update(part.strip().lower() for part in value.split(",") if part.strip())
    if not failing:
        logger.warning("chaos_header_ignored", header=header[:MAX_LOGGED_HEADER_CHARS])
    return frozenset(failing)
