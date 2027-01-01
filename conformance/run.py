#!/usr/bin/env python
"""Run dependency-free, headless infrastructure conformance profiles."""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class Result:
    capability: str
    check: str
    ok: bool
    detail: str


class ProfileError(ValueError):
    pass


def _load_profile(path: Path) -> dict[str, Any]:
    try:
        profile = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ProfileError(f"cannot load profile {path}: {exc}") from exc
    if not isinstance(profile, dict) or profile.get("version") != 1:
        raise ProfileError("profile must be an object with version: 1")
    if not isinstance(profile.get("checks"), list):
        raise ProfileError("profile checks must be a list")
    return profile


def _load_catalog(path: Path) -> set[str]:
    try:
        catalog = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ProfileError(f"cannot load capability catalog {path}: {exc}") from exc
    if not isinstance(catalog, dict) or catalog.get("version") != 1:
        raise ProfileError("capability catalog must be an object with version: 1")
    entries = catalog.get("capabilities")
    if not isinstance(entries, list):
        raise ProfileError("capability catalog capabilities must be a list")
    ids = [entry.get("id") for entry in entries if isinstance(entry, dict)]
    if len(ids) != len(entries) or not all(isinstance(item, str) and item for item in ids):
        raise ProfileError("every catalog capability needs a non-empty string id")
    if len(set(ids)) != len(ids):
        raise ProfileError("capability catalog contains duplicate ids")
    return set(ids)


def _json_path(value: Any, path: str) -> Any:
    """Resolve a deliberately small JSON path: dotted keys and [integer] indexes."""
    if not path:
        return value
    tokens = re.findall(r"(?:^|\.)([^.\[\]]+)|\[(\d+)\]", path)
    if not tokens:
        raise ProfileError(f"invalid json_path: {path!r}")
    consumed = "".join((f".{key}" if key else f"[{index}]") for key, index in tokens)
    if consumed.lstrip(".") != path.lstrip("."):
        raise ProfileError(f"invalid json_path: {path!r}")
    current = value
    try:
        for key, index in tokens:
            current = current[int(index)] if index else current[key]
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise ProfileError(f"json_path {path!r} does not resolve: {exc}") from exc
    return current


def evaluate(
    profile: dict[str, Any], roots: dict[str, Path], catalog: set[str] | None = None
) -> list[Result]:
    results: list[Result] = []
    for item in profile["checks"]:
        if not isinstance(item, dict):
            raise ProfileError("each check must be an object")
        capability = str(item.get("capability", "unspecified"))
        name = item.get("name")
        root_name = item.get("root")
        relative = item.get("file")
        kind = item.get("kind")
        if not all(isinstance(v, str) and v for v in (name, root_name, kind)):
            raise ProfileError("each check needs non-empty name, root, and kind")
        if catalog is not None and capability not in catalog:
            raise ProfileError(f"check {name!r} uses unknown capability {capability!r}")
        if kind != "source_contains" and (not isinstance(relative, str) or not relative):
            raise ProfileError(f"check {name!r} needs a non-empty file")
        if root_name not in roots:
            raise ProfileError(f"check {name!r} references unknown root {root_name!r}")
        root = roots[root_name].resolve()

        if kind == "exists":
            path = (root / relative).resolve()
            if path != root and root not in path.parents:
                raise ProfileError(f"check {name!r} escapes root {root_name!r}")
            results.append(Result(capability, name, path.is_file(), str(path)))
            continue
        if kind == "source_contains":
            patterns = item.get("patterns")
            files = item.get("files")
            if not isinstance(patterns, list) or not patterns or not all(isinstance(p, str) for p in patterns):
                raise ProfileError(f"check {name!r} needs a non-empty string patterns list")
            if not isinstance(files, list) or not files or not all(isinstance(p, str) for p in files):
                raise ProfileError(f"check {name!r} needs a non-empty string files glob list")
            candidates: set[Path] = set()
            ignored = {".git", ".terraform", ".venv", "node_modules", "dist", "build"}
            for pattern in files:
                if ".." in Path(pattern).parts or Path(pattern).is_absolute():
                    raise ProfileError(f"check {name!r} has unsafe source glob {pattern!r}")
                candidates.update(
                    p for p in root.glob(pattern)
                    if p.is_file() and not (set(p.relative_to(root).parts) & ignored)
                )
            contents: list[tuple[Path, str]] = []
            for candidate in sorted(candidates):
                resolved = candidate.resolve()
                if root == resolved or root in resolved.parents:
                    try:
                        contents.append((candidate, candidate.read_text(encoding="utf-8")))
                    except (OSError, UnicodeError):
                        continue
            missing = []
            for pattern in patterns:
                try:
                    if not any(re.search(pattern, content, re.MULTILINE) for _, content in contents):
                        missing.append(pattern)
                except re.error as exc:
                    raise ProfileError(f"check {name!r} has invalid regex {pattern!r}: {exc}") from exc
            ok = not missing
            detail = f"searched {len(contents)} source files under {root}; " + (
                "all patterns matched" if ok else "unmatched: " + ", ".join(f"/{p}/" for p in missing)
            )
            results.append(Result(capability, name, ok, detail))
            continue
        if kind not in {"contains", "not_contains", "json_equals"}:
            raise ProfileError(f"check {name!r} has unsupported kind {kind!r}")
        path = (root / relative).resolve()
        if path != root and root not in path.parents:
            raise ProfileError(f"check {name!r} escapes root {root_name!r}")
        if not path.is_file():
            results.append(Result(capability, name, False, f"missing file: {path}"))
            continue
        try:
            raw = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            results.append(Result(capability, name, False, f"cannot read {path}: {exc}"))
            continue

        try:
            if kind in {"contains", "not_contains"}:
                pattern = item.get("pattern")
                if not isinstance(pattern, str):
                    raise ProfileError(f"check {name!r} needs a string pattern")
                matched = re.search(pattern, raw, re.MULTILINE) is not None
                ok = matched if kind == "contains" else not matched
                detail = f"{path}: {'matched' if matched else 'did not match'} /{pattern}/"
            else:
                expected = item.get("expected")
                actual = _json_path(json.loads(raw), item.get("json_path", ""))
                ok = actual == expected
                detail = f"{path}:{item.get('json_path', '')} = {actual!r}; expected {expected!r}"
        except (json.JSONDecodeError, ProfileError, re.error) as exc:
            ok, detail = False, f"{path}: {exc}"
        results.append(Result(capability, name, ok, detail))
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, type=Path)
    parser.add_argument(
        "--catalog", type=Path,
        help="capability catalog; defaults to conformance/capabilities.json beside this runner",
    )
    parser.add_argument(
        "--root", action="append", default=[], metavar="NAME=PATH",
        help="bind a profile root; repeat for multiple source repositories",
    )
    args = parser.parse_args(argv)
    roots: dict[str, Path] = {}
    for binding in args.root:
        name, separator, value = binding.partition("=")
        if not separator or not name or not value or name in roots:
            parser.error(f"invalid or duplicate --root {binding!r}; expected NAME=PATH")
        roots[name] = Path(value)
    try:
        profile = _load_profile(args.profile)
        catalog_path = args.catalog or Path(__file__).with_name("capabilities.json")
        catalog = _load_catalog(catalog_path) if catalog_path.is_file() else None
        results = evaluate(profile, roots, catalog)
    except ProfileError as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 2
    for result in results:
        print(f"{'PASS' if result.ok else 'FAIL'} [{result.capability}] {result.check}: {result.detail}")
    failed = sum(not result.ok for result in results)
    print(f"\n{len(results) - failed} passed; {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
