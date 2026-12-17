"""What's-new prod-safe seed path (Suggestions #5).

The full seed is refused in production, so prod whats-new was
empty. The whats-new-only path seeds just the 15 launch entries
(idempotent by title) with no prod guard — safe by construction —
and entrypoint Step 3 runs it when the full seed is refused.
These tests prove the new path works in production AND the full
seed's refusal is unchanged.
"""
import asyncio
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import seed as seed_module
from app.database.base import BaseModel
from app.models.system import WhatsNewEntry


def _world(tmp_path, name):
    db_file = tmp_path / f"{name}.db"
    sync_engine = create_engine(f"sqlite:///{db_file}")
    BaseModel.metadata.create_all(sync_engine)
    async_engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file}", poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    factory = async_sessionmaker(async_engine, expire_on_commit=False)
    return SimpleNamespace(factory=factory)


async def _row_count(factory):
    async with factory() as db:
        rows = (await db.execute(select(WhatsNewEntry))).scalars().all()
    return len(rows)


def _production(monkeypatch):
    monkeypatch.setenv("ENV", "production")
    monkeypatch.delenv("ALLOW_PROD_SEED", raising=False)


def test_whats_new_only_seed_works_in_production(tmp_path, monkeypatch):
    world = _world(tmp_path, "prod_only")
    _production(monkeypatch)

    async def scenario():
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(seed_module, "AsyncSessionLocal", world.factory)
            first = await seed_module.run_whats_new_seed()
            assert first == (15, 0)
            second = await seed_module.run_whats_new_seed()
            assert second == (0, 15)
        assert await _row_count(world.factory) == 15

    asyncio.run(scenario())


def test_full_seed_still_refused_in_production(tmp_path, monkeypatch):
    world = _world(tmp_path, "prod_refused")
    _production(monkeypatch)

    async def scenario():
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(seed_module, "AsyncSessionLocal", world.factory)
            with pytest.raises(RuntimeError, match="ALLOW_PROD_SEED"):
                await seed_module.run_seed()
        # The refusal happens before any seeding — nothing landed.
        assert await _row_count(world.factory) == 0

    asyncio.run(scenario())


def test_prod_guard_allows_explicit_opt_in_and_non_prod(monkeypatch):
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("ALLOW_PROD_SEED", "true")
    seed_module.assert_prod_seed_allowed()  # no raise

    monkeypatch.setenv("ENV", "development")
    monkeypatch.delenv("ALLOW_PROD_SEED", raising=False)
    seed_module.assert_prod_seed_allowed()  # no raise

    monkeypatch.setenv("ENV", "production")
    monkeypatch.delenv("ALLOW_PROD_SEED", raising=False)
    with pytest.raises(RuntimeError, match="ALLOW_PROD_SEED"):
        seed_module.assert_prod_seed_allowed()
