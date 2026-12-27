"""Canonical headers shared by KPI workbook generation and import validation."""

import re
from dataclasses import dataclass
from typing import Any

EMPLOYEE_HEADERS = ("Date", "Email", "Employee Name", "Department", "Position", "Level", "Off Day")


class HeaderContractError(ValueError):
    """Raised when active formula metadata produces ambiguous workbook columns."""


@dataclass(frozen=True)
class MetricHeader:
    label: str
    key: str
    source: str


@dataclass(frozen=True)
class HeaderContract:
    headers: tuple[str, ...]
    metric_headers: tuple[MetricHeader, ...]

    def keys_for_formula(self, formula: Any) -> frozenset[str]:
        return frozenset(field.key for field in metric_headers_for_formula(formula))


def normalize_header(value) -> str:
    from app.core.normalize import normalize_key

    return normalize_key(value)


def _category_entries(formula: Any) -> list[dict[str, Any]]:
    return [
        category
        for category in (getattr(formula, "categories", None) or [])
        if isinstance(category, dict)
    ]


def _rule_metric_headers(
    categories: list[dict[str, Any]], scoring_rules: Any
) -> dict[str, MetricHeader]:
    # Only manual categories belong in Excel (Zenn): Attendance,
    # Discipline violations, Target actual. Others are auto.
    manual = [
        category for category in categories
        if str(category.get("kind") or "").upper() in {"ATTENDANCE", "DISCIPLINE", "CUSTOM"}
        or (
            not category.get("kind")
            and "အချိန်" not in str(category.get("name") or "")
            and "timeliness" not in str(category.get("name") or "").lower()
            and "late submission" not in str(category.get("name") or "").lower()
        )
    ]
    rule_labels = _rule_labels_by_key(manual)
    fields: dict[str, MetricHeader] = {}
    for rule in scoring_rules or []:
        persisted_name = str(getattr(rule, "rule_name", "") or "").strip()
        key = normalize_header(persisted_name)
        if not key:
            continue
        if key not in rule_labels:
            continue
        label = _rule_label_for_key(rule_labels, key, persisted_name)
        _add_field(fields, MetricHeader(label=label, key=key, source="rule"))
    return fields


def _rule_labels_by_key(
    categories: list[dict[str, Any]],
) -> dict[str, set[str]]:
    rule_labels: dict[str, set[str]] = {}
    for category in categories:
        for deduction in category.get("deductions") or []:
            if not isinstance(deduction, dict):
                continue
            label = deduction.get("name")
            key = normalize_header(label)
            if key:
                rule_labels.setdefault(key, set()).add(str(label).strip())
    return rule_labels


def _rule_label_for_key(
    rule_labels: dict[str, set[str]], key: str, persisted_name: str
) -> str:
    labels = rule_labels.get(key, set())
    if len(labels) > 1:
        ordered_labels = sorted(labels)
        raise HeaderContractError(
            "KPI header normalization collision between "
            f"'{ordered_labels[0]}' and '{ordered_labels[1]}'."
        )
    return next(iter(labels)) if len(labels) == 1 else persisted_name


def _target_metric_headers(
    categories: list[dict[str, Any]], fields: dict[str, MetricHeader]
) -> None:
    for category in categories:
        if str(category.get("evaluation_type", "DEDUCTION")).upper() != "TARGET":
            continue
        label = str(category.get("name") or "").strip()
        key = normalize_header(label)
        if key:
            _add_field(fields, MetricHeader(label=label, key=key, source="target category"))


FIXED_KIND_LABELS = {
    "ATTENDANCE": "Attendance",
    "DISCIPLINE": "Discipline / Compliance",
    "TARGET": "Target Actual",
}


def _fixed_kind_headers(categories: list[dict[str, Any]]):
    """Fixed-column mapping (Option A) or None for legacy template.

    Eligible when each fixed kind appears at most once and no CUSTOM
    category carries upload-fed deduction rules. TIMELINESS is auto.
    The fixed label is what humans see; the key stays the underlying
    rule/category key the engine already understands.
    """
    by_kind: dict[str, list[dict[str, Any]]] = {}
    for category in categories:
        kind = str(category.get("kind") or "CUSTOM").upper()
        by_kind.setdefault(kind, []).append(category)
    for kind in FIXED_KIND_LABELS:
        if len(by_kind.get(kind, [])) > 1:
            return None
    for category in by_kind.get("CUSTOM", []):
        if category.get("deductions"):
            return None
    if not any(kind in by_kind for kind in FIXED_KIND_LABELS):
        return None
    fields: dict[str, MetricHeader] = {}
    for kind, label in FIXED_KIND_LABELS.items():
        for category in by_kind.get(kind, []):
            if kind == "TARGET":
                key = normalize_header(category.get("name"))
            else:
                deductions = category.get("deductions") or []
                if not deductions:
                    return None
                for deduction in deductions:
                    rule_label = str(deduction.get("name") or "").strip()
                    key = normalize_header(rule_label)
                    if key:
                        _add_field(
                            fields,
                            MetricHeader(
                                label=rule_label, key=key, source=f"kind:{kind}"
                            ),
                        )
                continue
            if key:
                _add_field(
                    fields, MetricHeader(label=label, key=key, source=f"kind:{kind}")
                )
    return fields


def metric_headers_for_formula(formula: Any) -> tuple[MetricHeader, ...]:
    """Build formula columns from persisted scoring rules and category metadata."""
    categories = _category_entries(formula)
    fixed = _fixed_kind_headers(categories)
    if fixed is not None:
        return tuple(fixed[key] for key in sorted(fixed))
    fields = _rule_metric_headers(
        categories, getattr(formula, "scoring_rules", None)
    )
    _target_metric_headers(categories, fields)

    metadata_keys = {normalize_header(header) for header in EMPLOYEE_HEADERS}
    for field in fields.values():
        if field.key in metadata_keys:
            raise HeaderContractError(
                f"KPI metric '{field.label}' conflicts with an employee metadata column."
            )
    return tuple(fields[key] for key in sorted(fields))


def build_header_contract(formulas: list[Any]) -> HeaderContract:
    """Build one deterministic workbook schema for the selected population."""
    fields: dict[str, MetricHeader] = {}
    for formula in formulas:
        for field in metric_headers_for_formula(formula):
            _add_field(fields, field)
    metrics = tuple(fields[key] for key in sorted(fields))
    return HeaderContract(
        headers=(*EMPLOYEE_HEADERS, *(field.label for field in metrics)),
        metric_headers=metrics,
    )


def _add_field(fields: dict[str, MetricHeader], field: MetricHeader) -> None:
    if not field.label or not field.key:
        return
    existing = fields.get(field.key)
    if existing is None:
        fields[field.key] = field
        return
    if existing.label != field.label or existing.source != field.source:
        raise HeaderContractError(
            "KPI header normalization collision between "
            f"'{existing.label}' and '{field.label}'."
        )
