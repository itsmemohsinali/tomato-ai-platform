"""`tomato-refund-agent seed`: load or refresh the demo customers and orders."""

import argparse
import asyncio
from collections.abc import Sequence

from sqlalchemy.ext.asyncio import async_sessionmaker

from tomato_refund_agent.db import create_engine
from tomato_refund_agent.seed import seed
from tomato_refund_agent.settings import AgentSettings


async def _seed(settings: AgentSettings) -> int:
    engine = create_engine(settings.database_url)
    try:
        return await seed(async_sessionmaker(engine, expire_on_commit=False))
    finally:
        await engine.dispose()


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="tomato-refund-agent", description=__doc__)
    parser.add_argument("command", choices=["seed"])
    parser.parse_args(argv)
    count = asyncio.run(_seed(AgentSettings()))
    print(f"Seeded {count} orders.")  # noqa: T201 - the command's output
