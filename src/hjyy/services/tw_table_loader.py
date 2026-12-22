#!/usr/bin/env python3
"""
Zero-dependency typed JSON loader for exported 2022 TW (63.1.1.79) game tables.

Restores lossless Python types (int / str / tuple keys, tuple vs list values,
bytes, big ints, non-string dict keys) into read-only MappingProxyType objects,
conforming to M2_GAMEPLAY_DATA_SPEC.md §3.4.

Usage:
    from tw_table_loader import load_table, load_table_with_meta
    school_show = load_table("exported_tw_data/tables/school_show.json")
    assert school_show[1]["model_id"] == 1000
"""

from __future__ import annotations

import json
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping, Tuple

EXPECTED_BUILD = "63.1.1.79"


def decode_typed_value(val: Any, *, freeze: bool = True) -> Any:
    """Decode a typed JSON value back to exact Python types."""
    if isinstance(val, dict):
        if len(val) == 1:
            if "$tuple" in val:
                return tuple(decode_typed_value(x, freeze=freeze) for x in val["$tuple"])
            if "$bytes" in val:
                return bytes.fromhex(val["$bytes"])
            if "$int" in val:
                return int(val["$int"])
            if "$dict" in val:
                d = {
                    decode_typed_value(k, freeze=freeze): decode_typed_value(v, freeze=freeze)
                    for k, v in val["$dict"]
                }
                return MappingProxyType(d) if freeze else d
        d = {k: decode_typed_value(v, freeze=freeze) for k, v in val.items()}
        return MappingProxyType(d) if freeze else d
    if isinstance(val, list):
        items = [decode_typed_value(x, freeze=freeze) for x in val]
        return tuple(items) if freeze else items
    return val


def load_table_with_meta(
    path: str | Path,
    *,
    freeze: bool = True,
    expected_build: str | None = EXPECTED_BUILD,
) -> Tuple[dict[str, Any], Mapping[Any, Any]]:
    """Load an exported table JSON and return (metadata_dict, table_mapping)."""
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    if expected_build is not None and doc.get("build") != expected_build:
        raise ValueError(
            f"Unexpected build in {path}: got {doc.get('build')!r}, expected {expected_build!r}"
        )
    table: dict[Any, Any] = {}
    for row in doc["rows"]:
        key = decode_typed_value(row["key"], freeze=True)
        if key in table:
            raise ValueError(f"Duplicate key {key!r} in table {doc.get('table')!r}")
        table[key] = decode_typed_value(row["data"], freeze=freeze)
    meta = {k: v for k, v in doc.items() if k != "rows"}
    return meta, (MappingProxyType(table) if freeze else table)


def load_table(
    path: str | Path,
    *,
    freeze: bool = True,
    expected_build: str | None = EXPECTED_BUILD,
) -> Mapping[Any, Any]:
    """Load an exported table JSON and return its read-only row mapping."""
    _, table = load_table_with_meta(path, freeze=freeze, expected_build=expected_build)
    return table
