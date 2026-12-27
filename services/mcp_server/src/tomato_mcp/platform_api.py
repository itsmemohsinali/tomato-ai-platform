"""Names, budgets, provider health and single requests, read from the control plane.

This class sends GET requests only: it holds the admin token, and nothing here may change the
platform.
"""

import asyncio
import uuid
from collections.abc import Iterable
from typing import Any

import httpx
import structlog

logger = structlog.get_logger(__name__)

MAX_SUGGESTIONS = 5


class PlatformUnavailableError(Exception):
    """The control plane cannot be reached or refused the request."""


class UnknownTeamError(LookupError):
    """No single team matches; the message names the close matches."""


class UnknownRequestError(LookupError):
    pass


class PlatformApi:
    def __init__(self, http: httpx.AsyncClient) -> None:
        self._http = http

    async def search_teams(self, search: str, limit: int) -> list[dict[str, Any]]:
        found = await self._get("/api/v1/team-names", {"q": search, "limit": limit})
        teams: list[dict[str, Any]] = (found or {}).get("teams", [])
        return teams

    async def team(self, name_or_id: str) -> dict[str, Any]:
        """The one team meant by a name or an id: an exact name first, else a single match."""
        wanted = name_or_id.strip()
        if _is_uuid(wanted):
            if (team := await self._get(f"/api/v1/teams/{uuid.UUID(wanted)}")) is not None:
                return team
            raise UnknownTeamError(f"There is no team with the id {wanted}.")
        matches = await self.search_teams(wanted, 50) if wanted else []
        exact = [team for team in matches if team["name"].casefold() == wanted.casefold()]
        chosen = exact or matches
        if len(chosen) == 1:
            team = await self._get(f"/api/v1/teams/{chosen[0]['id']}")
            if team is not None:
                return team
        if not chosen:
            raise UnknownTeamError(f"There is no team called '{wanted[:100]}'.")
        names = ", ".join(f"{team['name']} ({team['id']})" for team in chosen[:MAX_SUGGESTIONS])
        raise UnknownTeamError(f"Several teams match '{wanted[:100]}'. Which one? {names}")

    async def team_names(self, team_ids: Iterable[str]) -> dict[str, str]:
        """Names by id; a team that no longer exists is left out."""
        ids = sorted({team_id for team_id in team_ids if _is_uuid(team_id)})
        teams = await asyncio.gather(*(self._get(f"/api/v1/teams/{team_id}") for team_id in ids))
        return {
            team_id: team["name"]
            for team_id, team in zip(ids, teams, strict=True)
            if team is not None
        }

    async def providers(self) -> list[dict[str, Any]]:
        found = await self._get("/api/v1/providers")
        providers: list[dict[str, Any]] = (found or {}).get("providers", [])
        return providers

    async def request(self, trace_id: uuid.UUID) -> dict[str, Any]:
        trace = await self._get(f"/api/v1/traces/{trace_id}")
        if trace is None:
            raise UnknownRequestError(f"There is no request with the trace id {trace_id}.")
        return trace

    async def close(self) -> None:
        await self._http.aclose()

    async def _get(
        self, path: str, parameters: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        """The JSON body, or None when it does not exist."""
        try:
            response = await self._http.get(path, params=parameters)
            if response.status_code == httpx.codes.NOT_FOUND:
                return None
            response.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("control_plane_failed", path=path, error=type(exc).__name__)
            raise PlatformUnavailableError("The control plane did not answer.") from exc
        body: dict[str, Any] = response.json()
        return body


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True
