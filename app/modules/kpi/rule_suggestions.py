"""Canonical scoring-rule-name suggestions for the Formula Builder.

Why this exists: the engine only standardizes case/whitespace
(``engine_helpers.standardize_key``), so a differently-worded rule name
never matches the Excel header or a task rejection's
``[KPI Deduction: <name>]`` — the deduction silently never fires.
Clicking a suggestion fills the EXACT name, so no typo can creep in
(same pattern as the category-name chips in ``superadmin-kpi.js``).

Where the names come from (no invented wording):

1. Existing formulas — the display names in each formula's
   ``categories`` JSON (``deductions[].name``), plus the
   ``scoring_rules`` rows. The save path stores ``rule_name`` /
   ``category_name`` STANDARDIZED (lowercase, single spaces), so the
   rows only carry keys; the JSON carries the display form the user
   typed and the Excel header shows. Both sources are merged and
   deduped by standardized key, keeping the first display form.
2. Seeds — the production seed data in ``app/database/seed.py``:
   ``ATTENDANCE_RULES`` (``"ရုံးနောက်ကျခြင်း"``,
   ``"ခွင့်မဲ့ပျက်ကွက်မှု"``) under the two attendance categories
   ``ATTENDANCE_SUPPORT_CATEGORY`` /
   ``ATTENDANCE_FLEXIBILITY_CATEGORY`` — the same two names the
   category chips seed with. The literals are duplicated here
   deliberately (the JS duplicates the category seeds the same way);
   a test pins them to ``seed.py`` so drift is caught.

What is NOT a seed: the late-submission name
(``engine.DEFAULT_LATE_CAT_NAME = "အချိန်မှီမတင်ပြခြင်း"``) is a
CATEGORY name, not a rule — the Timeliness category is system-fixed
and readonly in the builder, so groups under a Timeliness category
name are excluded (mirroring the JS
``isSystemTimelinessCategoryName`` check). The English
``"Late Arrival"`` in ``scripts/test_data_pack.py`` is test tooling,
not shipped seed data, so it is not seeded either — it still appears
whenever a real formula uses it (source 1).

Shape: the endpoint returns the rules GROUPED by category
(``{"groups": [{"category": ..., "rules": [...]}, ...]}``) so the
Frontend can filter client-side: standardize the picked category
name and show the group whose standardized category matches it; no
match means no chips (free text still works). Groups are sorted by
category name, rules alphabetically — deterministic.
"""

import json
from typing import Any

from app.modules.kpi.engine_helpers import standardize_key

SEED_RULE_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Attendance, Punctuality & Support",
        ("ရုံးနောက်ကျခြင်း", "ခွင့်မဲ့ပျက်ကွက်မှု"),
    ),
    (
        "Attendance, Punctuality & Flexibility",
        ("ရုံးနောက်ကျခြင်း", "ခွင့်မဲ့ပျက်ကွက်မှု"),
    ),
)


def _is_system_timeliness_category(name: str) -> bool:
    """Mirror the builder JS: the Timeliness row is system-fixed."""
    normalized = (name or "").strip().casefold()
    return (
        normalized == "အချိန်မှီမတင်ပြခြင်း"
        or "အချိန်မှီ" in normalized
        or "အချိန်မီ" in normalized
        or "နောက်ကျ" in normalized
        or "late submission" in normalized
        or "timeliness" in normalized
        or "late" in normalized
    )


def _formula_categories(formula: Any) -> list[Any]:
    raw = getattr(formula, "categories", None)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return []
    return raw if isinstance(raw, list) else []


def collect_rule_groups(formulas: Any) -> list[dict[str, Any]]:
    """Group distinct scoring-rule display names by category.

    ``formulas`` is any iterable of objects with ``categories`` (JSON
    list, or JSON string, of ``{"name": ..., "deductions":
    [{"name": ...}]}``) and ``scoring_rules`` (rows with
    ``category_name`` / ``rule_name``).
    """
    groups: dict[str, dict[str, Any]] = {}

    def _add(category_name: Any, rule_name: Any) -> None:
        category = str(category_name or "").strip()
        rule = str(rule_name or "").strip()
        if not category or not rule:
            return
        if _is_system_timeliness_category(category):
            return
        group = groups.setdefault(
            standardize_key(category),
            {"category": category, "rules": {}},
        )
        group["rules"].setdefault(standardize_key(rule), rule)

    for formula in formulas or []:
        for category in _formula_categories(formula):
            if not isinstance(category, dict):
                continue
            for deduction in category.get("deductions") or []:
                if isinstance(deduction, dict):
                    _add(category.get("name"), deduction.get("name"))
        for rule in getattr(formula, "scoring_rules", None) or []:
            _add(
                getattr(rule, "category_name", None),
                getattr(rule, "rule_name", None),
            )
    for category, rules in SEED_RULE_GROUPS:
        for rule in rules:
            _add(category, rule)
    return [
        {
            "category": group["category"],
            "rules": sorted(group["rules"].values(), key=str.casefold),
        }
        for group in sorted(
            groups.values(), key=lambda item: item["category"].casefold()
        )
    ]
