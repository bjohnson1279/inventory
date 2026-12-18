#!/usr/bin/env python3
"""Audit npm/pnpm overrides across JavaScript/TypeScript repositories.

Detects:
  - ORPHAN: Override targets a package not present anywhere in package-lock.json.
  - MAJOR_DOWNGRADE: Override forces a lower major version than a parent requester expects.
  - REDUNDANT_FLOOR: All parent requirers already satisfy or exceed the override's major/minor floor.
  - PNPM_OVERRIDE_DRIFT: pnpm-workspace.yaml overrides differ from package.json overrides.
"""

import argparse
import json
import os
import re
import sys
from pathlib import Path

DEFAULT_TARGETS = [
    "gql-ddd-inventory",
    "js-ddd-inventory",
    "react-ddd-inventory-client",
    "mcp-governance-gateway",
]


def flatten_overrides(overrides: dict, prefix: str = "") -> list[tuple[str, str, str]]:
    items: list[tuple[str, str, str]] = []
    for key, value in (overrides or {}).items():
        if isinstance(value, dict):
            items.extend(flatten_overrides(value, prefix=f"{prefix}{key} > "))
        else:
            items.append((f"{prefix}{key}", key, str(value)))
    return items


def split_override_key(raw_key: str) -> tuple[str, str]:
    if raw_key.startswith("@"):
        parts = raw_key[1:].split("@", 1)
        return "@" + parts[0], (parts[1] if len(parts) > 1 else "")
    parts = raw_key.split("@", 1)
    return parts[0], (parts[1] if len(parts) > 1 else "")


def parse_semver_tuple(spec: str) -> tuple[int, int, int] | None:
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", spec or "")
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def parse_pnpm_workspace_overrides(ws_path: Path) -> set[str]:
    if not ws_path.is_file():
        return set()
    keys: set[str] = set()
    in_overrides = False
    for raw_line in ws_path.read_text(encoding="utf-8").splitlines():
        if re.match(r"^overrides:\s*$", raw_line):
            in_overrides = True
            continue
        if in_overrides:
            if raw_line and not raw_line[0].isspace():
                break
            stripped = raw_line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if ":" in stripped:
                k = stripped.split(":", 1)[0].strip().strip("'\"")
                if k:
                    keys.add(k)
    return keys


def audit_target(repo_root: Path, target_rel: str) -> dict:
    target_dir = repo_root / target_rel
    pkg_path = target_dir / "package.json"
    lock_path = target_dir / "package-lock.json"
    ws_path = target_dir / "pnpm-workspace.yaml"

    if not pkg_path.is_file() or not lock_path.is_file():
        return {"target": target_rel, "total_overrides": 0, "findings": []}

    pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    packages = lock.get("packages", {})

    overrides = flatten_overrides(pkg.get("overrides", {}))
    findings: list[dict] = []

    for full_key, raw_key, target_spec in overrides:
        pkg_name, cond_spec = split_override_key(raw_key)
        override_ver = parse_semver_tuple(target_spec)
        cond_ver = parse_semver_tuple(cond_spec) if cond_spec else None

        resolved: list[tuple[str, str]] = []
        requirers: list[tuple[str, str]] = []

        for path, info in packages.items():
            if path == f"node_modules/{pkg_name}" or path.endswith(f"/node_modules/{pkg_name}"):
                resolved.append((path, info.get("version", "")))
            for field in ("dependencies", "optionalDependencies", "devDependencies"):
                deps = info.get(field) or {}
                if pkg_name in deps:
                    requirers.append((path or "<root>", str(deps[pkg_name])))

        if not resolved:
            findings.append({
                "kind": "ORPHAN",
                "override": full_key,
                "spec": target_spec,
                "detail": f"Package `{pkg_name}` is not present anywhere in package-lock.json.",
            })
            continue

        if cond_ver is not None:
            matching_req = [
                (r, s) for r, s in requirers
                if (sv := parse_semver_tuple(s)) is not None and sv[0] == cond_ver[0]
            ]
            if not matching_req:
                findings.append({
                    "kind": "ORPHAN",
                    "override": full_key,
                    "spec": target_spec,
                    "detail": f"No package requires `{pkg_name}` on major {cond_ver[0]}.x.",
                })
                continue

        if override_ver is not None and requirers and not full_key.startswith(f"{pkg_name}"):
            # Nested override (e.g., exceljs > unzipper): scope check to parent only
            parent_name = full_key.split(" > ", 1)[0]
            scoped_reqs = [(r, s) for r, s in requirers if r.endswith(f"/{parent_name}")]
        else:
            scoped_reqs = requirers

        if override_ver is not None and scoped_reqs:
            # Check for accidental major downgrade (e.g. ^3.1.9 overriding a parent's ^4.0.0)
            downgraded = [
                f"{r}({s})"
                for r, s in scoped_reqs
                if s.startswith("^")
                and (sv := parse_semver_tuple(s)) is not None
                and sv[0] > override_ver[0]
                and not target_spec.startswith(">=")
            ]
            if downgraded:
                findings.append({
                    "kind": "MAJOR_DOWNGRADE",
                    "override": full_key,
                    "spec": target_spec,
                    "detail": f"Override `{target_spec}` downgrades parent requirement(s): {', '.join(downgraded[:3])}.",
                })
                continue

            # Check if every requester already demands >= override version on the same major
            all_natively_satisfied = True
            for _, req_spec in scoped_reqs:
                req_ver = parse_semver_tuple(req_spec)
                if req_ver is None:
                    all_natively_satisfied = False
                    break
                if cond_ver is not None and req_ver[0] != cond_ver[0]:
                    continue
                if req_spec.startswith("^") or req_spec.startswith(">="):
                    if req_ver[0] != override_ver[0] or req_ver < override_ver:
                        all_natively_satisfied = False
                        break
                else:
                    # Exact pin: only satisfied if pinned version >= override_ver
                    if req_ver < override_ver:
                        all_natively_satisfied = False
                        break

            if all_natively_satisfied:
                findings.append({
                    "kind": "REDUNDANT_FLOOR",
                    "override": full_key,
                    "spec": target_spec,
                    "detail": f"All requirers already require >= `{target_spec}` natively.",
                })

    if ws_path.is_file():
        npm_top_keys = set((pkg.get("overrides") or {}).keys())
        pnpm_keys = parse_pnpm_workspace_overrides(ws_path)
        extra_pnpm = sorted(pnpm_keys - npm_top_keys)
        missing_pnpm = sorted(npm_top_keys - pnpm_keys)
        if extra_pnpm or missing_pnpm:
            parts = []
            if extra_pnpm:
                parts.append(f"extra in pnpm-workspace.yaml: {', '.join(extra_pnpm)}")
            if missing_pnpm:
                parts.append(f"missing from pnpm-workspace.yaml: {', '.join(missing_pnpm)}")
            findings.append({
                "kind": "PNPM_OVERRIDE_DRIFT",
                "override": "pnpm-workspace.yaml",
                "spec": "",
                "detail": "; ".join(parts),
            })

    return {
        "target": target_rel,
        "total_overrides": len(overrides),
        "findings": findings,
    }


def render_markdown(results: list[dict]) -> str:
    total_overrides = sum(r["total_overrides"] for r in results)
    total_findings = sum(len(r["findings"]) for r in results)
    lines = [
        "### Weekly npm/pnpm Override Hygiene Audit",
        "",
        f"Scanned **{len(results)}** targets (**{total_overrides}** active overrides, **{total_findings}** stale/drift finding(s)).",
        "",
        "| Target | Active Overrides | Findings | Status |",
        "| :--- | :---: | :---: | :---: |",
    ]
    for r in results:
        status = "Clean" if not r["findings"] else "Action Recommended"
        lines.append(
            f"| `{r['target']}` | {r['total_overrides']} | {len(r['findings'])} | {status} |"
        )

    if total_findings > 0:
        lines.extend(["", "#### Findings", ""])
        for r in results:
            if not r["findings"]:
                continue
            lines.append(f"**`{r['target']}`**")
            for f in r["findings"]:
                spec_part = f" (`{f['spec']}`)" if f["spec"] else ""
                lines.append(f"- **[{f['kind']}]** `{f['override']}`{spec_part}: {f['detail']}")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit npm/pnpm overrides for staleness and drift.")
    parser.add_argument("--root", default=".", help="Workspace root directory")
    parser.add_argument("--targets", nargs="*", default=DEFAULT_TARGETS, help="Relative target directories")
    parser.add_argument("--markdown-out", default="", help="Optional path to write Markdown report")
    parser.add_argument("--json-out", default="", help="Optional path to write JSON report")
    parser.add_argument("--fail-on-findings", action="store_true", help="Exit 1 if any findings exist")
    args = parser.parse_args()

    repo_root = Path(args.root).resolve()
    results = [audit_target(repo_root, t) for t in args.targets]
    markdown = render_markdown(results)

    print(markdown)
    if args.markdown_out:
        Path(args.markdown_out).write_text(markdown, encoding="utf-8")
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(results, indent=2), encoding="utf-8")

    total_findings = sum(len(r["findings"]) for r in results)
    if args.fail_on_findings and total_findings > 0:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
