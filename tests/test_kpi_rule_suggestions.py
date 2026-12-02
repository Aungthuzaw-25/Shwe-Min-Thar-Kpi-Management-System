"""Scoring-rule-name suggestions for the Formula Builder.

The endpoint returns the rules GROUPED by category so the Frontend can
show only the picked category's rules (contextual, not a flat list).
Seeds come from the production seed data; existing names come from the
formulas themselves. No invented wording anywhere.
"""

import asyncio
from types import SimpleNamespace

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.core.dependencies import get_current_user
from app.database.connection import get_db
from app.modules.kpi.router import router
from app.modules.kpi.rule_suggestions import SEED_RULE_GROUPS, collect_rule_groups


def _formula(categories=None, rules=None):
    return SimpleNamespace(
        categories=categories if categories is not None else [],
        scoring_rules=[
            SimpleNamespace(category_name=cat, rule_name=name)
            for cat, name in (rules or [])
        ],
    )


def test_groups_collect_display_names_from_categories_json():
    groups = collect_rule_groups(
        [
            _formula(
                categories=[
                    {
                        "name": "Attendance",
                        "deductions": [
                            {"name": "Late Arrival"},
                            {"name": "Absent Days"},
                        ],
                    },
                    {"name": "Sales", "evaluation_type": "TARGET", "deductions": []},
                ]
            )
        ]
    )
    attendance = next(g for g in groups if g["category"] == "Attendance")
    assert attendance["rules"] == ["Absent Days", "Late Arrival"]
    assert all(g["category"] != "Sales" for g in groups)


def test_groups_dedupe_by_standardized_key_keeping_display_form():
    groups = collect_rule_groups(
        [
            _formula(
                categories=[
                    {"name": "Attendance", "deductions": [{"name": "Late Arrival"}]}
                ],
                rules=[("attendance", "late arrival"), ("Attendance", "LATE  ARRIVAL")],
            )
        ]
    )
    attendance = next(g for g in groups if g["category"] == "Attendance")
    assert attendance["rules"] == ["Late Arrival"]


def test_groups_merge_seeds_under_both_attendance_categories():
    groups = collect_rule_groups([])
    assert {g["category"] for g in groups} == {
        "Attendance, Punctuality & Support",
        "Attendance, Punctuality & Flexibility",
    }
    for group in groups:
        assert group["rules"] == ["ခွင့်မဲ့ပျက်ကွက်မှု", "ရုံးနောက်ကျခြင်း"]
    seeded = collect_rule_groups(
        [
            _formula(
                categories=[
                    {
                        "name": "Attendance, Punctuality & Support",
                        "deductions": [{"name": "ရုံးနောက်ကျခြင်း"}],
                    }
                ]
            )
        ]
    )
    support = next(
        g for g in seeded if g["category"] == "Attendance, Punctuality & Support"
    )
    assert support["rules"] == ["ခွင့်မဲ့ပျက်ကွက်မှု", "ရုံးနောက်ကျခြင်း"]


def test_seed_names_match_production_seed_data():
    """The literals must track app/database/seed.py::ATTENDANCE_RULES."""
    from app.database.seed import (
        ATTENDANCE_FLEXIBILITY_CATEGORY,
        ATTENDANCE_RULES,
        ATTENDANCE_SUPPORT_CATEGORY,
    )

    seed_names = sorted(ded["name"] for ded in ATTENDANCE_RULES)
    assert {
        category: tuple(sorted(rules)) for category, rules in SEED_RULE_GROUPS
    } == {
        ATTENDANCE_SUPPORT_CATEGORY: tuple(seed_names),
        ATTENDANCE_FLEXIBILITY_CATEGORY: tuple(seed_names),
    }


def test_groups_exclude_timeliness_and_skip_bad_rows():
    groups = collect_rule_groups(
        [
            _formula(
                categories=[
                    {
                        "name": "အချိန်မှီမတင်ပြခြင်း",
                        "deductions": [{"name": "Late Submission"}],
                    },
                    {"name": "  ", "deductions": [{"name": "Blank Category"}]},
                    {"name": "Quality", "deductions": [{"name": "  "}, "not-a-dict"]},
                    "not-a-dict",
                ]
            )
        ]
    )
    assert all("အချိန်မှီ" not in g["category"] for g in groups)
    assert all("Blank Category" not in g["rules"] for g in groups)
    assert all(g["category"] != "Quality" for g in groups)


def test_groups_handle_json_string_categories_and_sort():
    groups = collect_rule_groups(
        [
            _formula(
                categories=(
                    '[{"name": "Quality", "deductions": [{"name": "Defect Count"}]},'
                    ' {"name": "Attendance", "deductions": [{"name": "Late Arrival"}]}]'
                )
            )
        ]
    )
    assert [g["category"] for g in groups] == [
        "Attendance",
        "Attendance, Punctuality & Flexibility",
        "Attendance, Punctuality & Support",
        "Quality",
    ]


class _Scalars:
    def __init__(self, values):
        self._values = values

    def all(self):
        return self._values


class _ExecuteResult:
    def __init__(self, values):
        self._values = values

    def scalars(self):
        return _Scalars(self._values)


class _FakeDb:
    def __init__(self, formulas):
        self.formulas = formulas

    async def execute(self, _statement):
        return _ExecuteResult(self.formulas)


def test_rules_available_endpoint_returns_grouped_suggestions():
    async def scenario():
        app = FastAPI()
        app.include_router(router, prefix="/api/v1/kpi")
        formulas = [
            _formula(
                categories=[
                    {"name": "Attendance", "deductions": [{"name": "Late Arrival"}]}
                ],
                rules=[("attendance", "late arrival")],
            )
        ]
        fake_db = _FakeDb(formulas)
        admin = SimpleNamespace(role=SimpleNamespace(name="Super Admin"))

        async def override_db():
            yield fake_db

        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[get_current_user] = lambda: admin
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get("/api/v1/kpi/rules/available")
            assert response.status_code == 200, response.text
            groups = response.json()["groups"]
            attendance = next(g for g in groups if g["category"] == "Attendance")
            assert attendance["rules"] == ["Late Arrival"]
            support = next(
                g
                for g in groups
                if g["category"] == "Attendance, Punctuality & Support"
            )
            assert "ရုံးနောက်ကျခြင်း" in support["rules"]

    asyncio.run(scenario())
