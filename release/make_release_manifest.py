#!/usr/bin/env python3
"""Create a release manifest for artifacts built from an exact Git commit."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata as importlib_metadata
import json
import platform
import subprocess
import sys
import zipfile
from email.parser import Parser
from pathlib import Path


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(16 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def git(repo: Path, *arguments: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *arguments],
        check=True,
        text=True,
        stdout=subprocess.PIPE,
    )
    return result.stdout.strip()


def wheel_version(path: Path) -> str:
    with zipfile.ZipFile(path) as archive:
        names = [name for name in archive.namelist() if name.endswith(".dist-info/METADATA")]
        if len(names) != 1:
            raise ValueError(f"wheel has {len(names)} METADATA files")
        metadata = Parser().parsestr(archive.read(names[0]).decode("utf-8"))
    return str(metadata["Version"])


def artifact(path: Path) -> dict[str, object]:
    return {
        "filename": path.name,
        "bytes": path.stat().st_size,
        "sha256": sha256(path),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--wheel", action="append", required=True)
    parser.add_argument("--source-archive", required=True)
    parser.add_argument("--model-provenance", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--expected-tag", default="v1.0.0-rc4")
    parser.add_argument("--expected-version", default="1.0.0rc4")
    parser.add_argument("--expected-release", default="1.0.0-rc4")
    args = parser.parse_args()

    repo = Path(args.repo).resolve()
    wheels = [Path(path).resolve() for path in args.wheel]
    source_archive = Path(args.source_archive).resolve()
    model_path = Path(args.model_provenance).resolve()
    output = Path(args.output).resolve()
    status = git(repo, "status", "--porcelain=v1", "--untracked-files=all")
    if status:
        raise SystemExit("release manifest requires a clean Git worktree")
    exact_tag = git(repo, "describe", "--tags", "--exact-match", "HEAD")
    if exact_tag != args.expected_tag:
        raise SystemExit(f"HEAD tag {exact_tag!r} != {args.expected_tag!r}")
    versions = {wheel_version(path) for path in wheels}
    if versions != {args.expected_version}:
        raise SystemExit(f"wheel versions {versions} != {args.expected_version!r}")

    schema_lock_path = repo / "schemas" / "SCHEMA_LOCK.json"
    build_requirements_path = repo / "release/build-requirements.txt"
    runtime_requirements_path = repo / "environments/muxi-c550-rc4-requirements.txt"
    historical_runtime_lock_path = repo / "environments/muxi-c550-v1-runtime-lock.json"
    schema_lock = json.loads(schema_lock_path.read_text(encoding="utf-8"))
    model = json.loads(model_path.read_text(encoding="utf-8"))
    if model.get("match") is not True:
        raise SystemExit("model provenance is not a frozen-asset match")
    manifest = {
        "format": "genosarc-release-manifest-v1",
        "release": {"name": "GenosArc", "status": "frozen", "channel": "rc"},
        "project": {
            "repository": "https://github.com/lijiongzhen/GenosArc",
            "maintainer": {
                "name": "Jiongzhen Li",
                "email": "lijiongzhen@genomics.cn",
                "github": "lijiongzhen",
            },
            "copyright_holder_status": "pending",
        },
        "package": {
            "distribution": "genosarc",
            "version": args.expected_version,
            "release": args.expected_release,
        },
        "git": {
            "commit": git(repo, "rev-parse", "HEAD"),
            "tree": git(repo, "rev-parse", "HEAD^{tree}"),
            "exact_tag": exact_tag,
            "commit_timestamp": git(repo, "show", "-s", "--format=%cI", "HEAD"),
            "author": git(repo, "show", "-s", "--format=%an <%ae>", "HEAD"),
        },
        "artifacts": {
            "wheels": [artifact(path) for path in wheels],
            "source_archive": artifact(source_archive),
        },
        "schema": {
            "lock_file": "schemas/SCHEMA_LOCK.json",
            "lock_sha256": sha256(schema_lock_path),
            "lock": schema_lock,
        },
        "runtime_environment": {
            "requirements_file": runtime_requirements_path.relative_to(repo).as_posix(),
            "requirements_sha256": sha256(runtime_requirements_path),
            "historical_lock_file": historical_runtime_lock_path.relative_to(repo).as_posix(),
            "historical_lock_sha256": sha256(historical_runtime_lock_path),
            "accelerator_stack": "vendor-provided MetaX C550 runtime",
        },
        "model": {
            "repository": model["model_repository"],
            "revision": model["model_revision"],
            "asset_set_sha256": model["aggregate_sha256"],
            "file_count": model["file_count"],
            "total_bytes": model["total_bytes"],
            "provenance_report": model_path.name,
            "provenance_report_sha256": sha256(model_path),
        },
        "build": {
            "python": sys.version,
            "platform": platform.platform(),
            "source": "git archive of the recorded commit",
            "requirements_file": build_requirements_path.relative_to(repo).as_posix(),
            "requirements_sha256": sha256(build_requirements_path),
            "tools": {
                name: importlib_metadata.version(name)
                for name in ("pip", "setuptools", "wheel")
            },
        },
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(f".{output.name}.tmp")
    temporary.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    temporary.replace(output)
    print(json.dumps(manifest, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
