"""Numbered pages for the admin lists: a page of rows and how many rows there are in all."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated

from fastapi import Query

MAX_PAGE = 100_000
PageNumber = Annotated[int, Query(ge=1, le=MAX_PAGE)]


@dataclass(frozen=True, slots=True)
class Page[T]:
    rows: Sequence[T]
    total: int


def offset_of(page: int, limit: int) -> int:
    return (page - 1) * limit
