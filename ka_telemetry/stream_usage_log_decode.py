"""Decode stored log exports using the caller's record factories and attribute operations."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any


def read_log_lines(
    lines: list[str], *, record_factory: Callable[..., Any], result_factory: Callable[..., Any],
    flatten_attributes: Callable[[Any], dict[str, Any]],
    has_array_or_object_key: Callable[[Any], bool],
) -> Any:
    def is_wrong_kind(container: Any, kind: type) -> bool:
        return container is not None and not isinstance(container, kind)

    def is_stray(entries: Any) -> bool:
        """Whether the array `entries` (`None` reads as empty) holds an entry that is not an
        object, `null` included."""
        return any(not isinstance(entry, dict) for entry in entries or [])

    def has_unusable_attribute(attributes: Any) -> bool:
        """Whether the `attributes` list holds an entry that is not an object, an object whose
        `key` is absent or `null`, or one whose `key` is an array or an object."""
        return (
            is_stray(attributes)
            or any(attribute.get("key") is None for attribute in attributes or [])
            or has_array_or_object_key(attributes)
        )

    def has_unreadable_shape(body: dict) -> bool:
        """Whether any container place under `body` holds the wrong kind, any array it walks
        holds an entry that is not an object, or any attribute it visits has no usable `key`.
        The line is accepted or rejected before any of it is flattened."""
        resource_logs = body.get("resourceLogs")
        if is_wrong_kind(resource_logs, list) or is_stray(resource_logs):
            return True
        for resource_log in resource_logs or []:
            resource = resource_log.get("resource")
            if is_wrong_kind(resource, dict):
                return True
            resource_attributes = (resource or {}).get("attributes")
            if is_wrong_kind(resource_attributes, list):
                return True
            if has_unusable_attribute(resource_attributes):
                return True
            scope_logs = resource_log.get("scopeLogs")
            if is_wrong_kind(scope_logs, list) or is_stray(scope_logs):
                return True
            for scope_log in scope_logs or []:
                log_records = scope_log.get("logRecords")
                if is_wrong_kind(log_records, list) or is_stray(log_records):
                    return True
                for log_record in log_records or []:
                    record_attributes = log_record.get("attributes")
                    if is_wrong_kind(record_attributes, list):
                        return True
                    if has_unusable_attribute(record_attributes):
                        return True
        return False

    records: list[Any] = []
    skipped = 0
    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        try:
            outer = json.loads(line)
        except (ValueError, TypeError):
            skipped += 1
            continue
        if not isinstance(outer, dict):
            skipped += 1
            continue
        body = outer.get("body")
        if not isinstance(body, dict) or not body:
            skipped += 1
            continue
        if has_unreadable_shape(body):
            skipped += 1
            continue
        for resource_log in body.get("resourceLogs") or []:
            resource_attrs = flatten_attributes(
                (resource_log.get("resource") or {}).get("attributes")
            )
            for scope_log in resource_log.get("scopeLogs") or []:
                for log_record in scope_log.get("logRecords") or []:
                    records.append(
                        record_factory(
                            record_attrs=flatten_attributes(log_record.get("attributes")),
                            resource_attrs=resource_attrs,
                        )
                    )
    return result_factory(records=tuple(records), skipped=skipped)
