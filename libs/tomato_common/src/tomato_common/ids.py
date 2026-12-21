import uuid

from uuid_utils.compat import uuid7


def new_id() -> uuid.UUID:
    """Time-ordered UUIDv7: index friendly in Postgres and sortable in ClickHouse."""
    return uuid7()
