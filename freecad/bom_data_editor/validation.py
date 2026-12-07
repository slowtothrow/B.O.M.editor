# SPDX-License-Identifier: MIT
"""Validation engine for BOM Data Editor."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from typing import Dict, List, Sequence

from ._log import log_ignored
from .models import BOMRow, ValidationIssue, ValidationRule


def default_validation_rules() -> List[ValidationRule]:
    """Provide helpful starter rules (disabled by default until the user enables them)."""
    return [
        ValidationRule(
            rule_id="req_label",
            column_key="Label",
            rule_type="required",
            parameter="",
            message="Label must not be empty.",
            enabled=True,
        ),
        ValidationRule(
            rule_id="req_part_number",
            column_key="PartNumber",
            rule_type="required",
            parameter="",
            message="PartNumber is required.",
            enabled=False,
        ),
        ValidationRule(
            rule_id="fmt_part_number",
            column_key="PartNumber",
            rule_type="regex",
            parameter=r"^[A-Z0-9][A-Z0-9\-_.]{1,31}$",
            message="PartNumber must be uppercase alphanumeric with '-', '_', or '.'.",
            enabled=False,
        ),
    ]


def validate_rows(
    rows: Sequence[BOMRow],
    rules: Sequence[ValidationRule],
) -> List[ValidationIssue]:
    """Validate all rows against enabled rules and populate cell.validation_errors."""
    # Clear previous errors first.
    for row in rows:
        for cell in row.cells.values():
            cell.validation_errors.clear()

    active_rules = [r for r in rules if r.enabled]
    if not active_rules:
        return []

    issues: List[ValidationIssue] = []

    # Pre-compile regex rules.
    compiled_regex: Dict[str, re.Pattern] = {}
    for rule in active_rules:
        if rule.rule_type == "regex" and rule.parameter:
            try:
                compiled_regex[rule.rule_id] = re.compile(rule.parameter)
            except re.error:
                pass

    # Pre-compute uniqueness counts for "unique" rules.
    unique_counts: Dict[str, Dict[str, int]] = {}
    for rule in active_rules:
        if rule.rule_type == "unique":
            counts: Dict[str, int] = defaultdict(int)
            for row in rows:
                cell = row.cells.get(rule.column_key)
                if cell is None:
                    continue
                val = str(cell.current_value or "").strip()
                if val:
                    counts[val] += 1
            unique_counts[rule.rule_id] = counts

    for row in rows:
        label_cell = row.cells.get("Label")
        obj_label = (
            str(label_cell.current_value)
            if label_cell is not None
            else row.primary_ref.obj_name
        )

        for rule in active_rules:
            cell = row.cells.get(rule.column_key)
            if cell is None:
                continue

            raw_val = "" if cell.current_value is None else str(cell.current_value)
            val = raw_val.strip()
            failed = False
            default_msg = ""

            if rule.rule_type == "required":
                if not val:
                    failed = True
                    default_msg = f"{rule.column_key} is required."

            elif rule.rule_type == "regex":
                pattern = compiled_regex.get(rule.rule_id)
                if pattern is not None and val and not pattern.match(val):
                    failed = True
                    default_msg = (
                        f"{rule.column_key} value '{val}' does not match pattern "
                        f"'{rule.parameter}'."
                    )

            elif rule.rule_type == "allowed_values":
                allowed = {
                    v.strip()
                    for v in rule.parameter.split(",")
                    if v.strip()
                }
                if allowed and val and val not in allowed:
                    failed = True
                    default_msg = (
                        f"{rule.column_key} value '{val}' is not in allowed values: "
                        f"{', '.join(sorted(allowed))}."
                    )

            elif rule.rule_type == "unique":
                if val and unique_counts.get(rule.rule_id, {}).get(val, 0) > 1:
                    failed = True
                    default_msg = f"{rule.column_key} value '{val}' is duplicated."

            if failed:
                msg = rule.message or default_msg
                cell.validation_errors.append(msg)
                issues.append(
                    ValidationIssue(
                        row_id=row.row_id,
                        obj_label=obj_label,
                        column_key=rule.column_key,
                        rule_id=rule.rule_id,
                        message=msg,
                    )
                )

    return issues


def serialize_rules(rules: Sequence[ValidationRule]) -> str:
    return json.dumps([r.to_dict() for r in rules])


def deserialize_rules(raw_json: str) -> List[ValidationRule]:
    if not raw_json:
        return default_validation_rules()
    try:
        data = json.loads(raw_json)
        if isinstance(data, list):
            return [ValidationRule.from_dict(item) for item in data if isinstance(item, dict)]
    except Exception as exc:
        log_ignored("saved validation rules unreadable; using defaults", exc)
    return default_validation_rules()
