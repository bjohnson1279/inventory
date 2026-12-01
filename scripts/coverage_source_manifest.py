"""List owned runtime source at the gitlinks recorded by an inventory commit."""

import argparse
import json
import subprocess
from pathlib import Path, PurePosixPath


ROOT = Path(__file__).resolve().parents[1]

# The report format names describe the file-level reports we will reconcile
# against this manifest. The runtime scope is independent of runner filters.
MODULES = {
    "gql-ddd-inventory": ("src", {".ts"}, (), "istanbul-json"),
    "js-ddd-inventory": ("src", {".ts"}, (), "istanbul-json"),
    "php-ddd-inventory": ("src", {".php"}, (
        "public/index.php",
        "scripts/outbox-worker.php",
        "scripts/queue-worker.php",
        "scripts/report-worker.php",
        "scripts/retry-shopify-syncs.php",
        "scripts/webhook-worker.php",
    ), "php-xdebug-json"),
    "python-ddd-inventory": ("src", {".py"}, (
        "scripts/dispatch_integrations.py",
        "scripts/run_outbox_worker.py",
        "scripts/run_reporting.py",
    ), "coverage-py-json"),
    "react-ddd-inventory-client": (
        "src", {".ts", ".tsx", ".js", ".jsx"}, ("public/sw.js",), "istanbul-json"
    ),
    "inventory-python-sidecar": ("app", {".py"}, (), "coverage-py-json"),
}


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args]).decode("utf-8")


def tree(repo, revision, *, recursive=False):
    options = ["-r"] if recursive else []
    for entry in git(repo, "ls-tree", "-z", *options, revision).split("\0"):
        if entry:
            metadata, path = entry.split("\t", 1)
            mode, kind, sha = metadata.split()
            yield mode, kind, sha, path


def exclusion(path):
    if path.name.endswith((".d.ts", ".d.mts", ".d.cts")):
        return "Type declaration"
    if (
        set(path.parts[:-1]) & {"test", "tests", "__tests__", "__mocks__"}
        or path.name.endswith((".test.ts", ".test.tsx", ".test.js", ".test.jsx",
                               ".spec.ts", ".spec.tsx", ".spec.js", ".spec.jsx"))
        or (path.suffix == ".py" and
            (path.name.startswith("test_") or path.name == "conftest.py"))
    ):
        return "Test code or test support"
    return None


def manifest(revision):
    parent = git(ROOT, "rev-parse", "--verify", f"{revision}^{{commit}}").strip()
    pins = {
        path: sha for mode, _, sha, path in tree(ROOT, parent) if mode == "160000"
    }
    if pins.keys() != MODULES.keys():
        raise ValueError(f"Coverage scopes and gitlinks differ: {sorted(pins.keys() ^ MODULES.keys())}")

    modules = {}
    for name, (source_root, extensions, entrypoints, report_format) in MODULES.items():
        sha = pins[name]
        sources = {
            path for mode, kind, _, path in tree(ROOT / name, sha, recursive=True)
            if mode in {"100644", "100755"} and kind == "blob"
        }
        missing = set(entrypoints) - sources
        if missing:
            raise ValueError(f"{name} is missing expected runtime entrypoints: {sorted(missing)}")
        included = list(entrypoints)
        excluded = {}
        for path in sorted(sources):
            source_path = PurePosixPath(path)
            if name == "php-ddd-inventory" and path.startswith("frontend/src/"):
                excluded[path] = "Standalone frontend outside the parent application deployment"
                continue
            if source_path.parts[0] != source_root or source_path.suffix not in extensions:
                continue
            reason = exclusion(source_path)
            if reason:
                excluded[path] = reason
            else:
                included.append(path)
        if len(included) == len(entrypoints):
            raise ValueError(f"{name} has no runtime files under {source_root}/ at {sha}")
        modules[name] = {
            "revision": sha,
            "report_format": report_format,
            "source_root": source_root,
            "files": sorted(set(included)),
            "exclusions": excluded,
        }
    return {"schema_version": 1, "parent_revision": parent, "submodules": modules}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", default="HEAD", help="Parent commit to inspect")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = manifest(args.revision)
    except (ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\nInitialize the six submodules at the requested revision.\n")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
