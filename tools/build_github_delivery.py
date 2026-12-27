#!/usr/bin/env python3
"""Build an upload bundle that preserves the existing repository's legacy root."""
from __future__ import annotations

import argparse
import hashlib
import json
import zipfile
from pathlib import Path


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(4 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--dist", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="new delivery ZIP")
    args = parser.parse_args()
    source, dist, output = args.source.resolve(), args.dist.resolve(), args.output.resolve()
    if output.is_relative_to(source):
        parser.error("output must be outside the source tree")
    package = source / "src/genosarc_w512"
    manifest = json.loads((package / "release_manifest.json").read_text())
    for name, expected in manifest["files_sha256"].items():
        if sha256(package / name) != expected:
            raise ValueError(f"frozen file differs: {name}")
    version = manifest["version"]
    prefix = f"GenosArc_W512_v{version}_GitHub/"
    excluded = {"__pycache__", ".git", ".venv", "venv", "build", "dist", ".pytest_cache"}
    repository = []
    for path in sorted(source.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(source)
        if any(part in excluded or part.endswith(".egg-info") for part in relative.parts):
            continue
        if relative.parts[0] == ".github" or path.suffix in (".pyc", ".pyo"):
            continue
        if path.suffix in (".safetensors", ".bin", ".gfra1", ".whl"):
            raise ValueError(f"unexpected model/archive/build asset in source: {relative}")
        repository.append((path, "w512/" + relative.as_posix()))
    repository.append((source / "tools/github-w512-ci.yml", ".github/workflows/w512-ci.yml"))
    if len(repository) > 100 or any(path.stat().st_size > 25 * 1024 * 1024 for path, _ in repository):
        raise ValueError("repository payload exceeds one GitHub web upload")
    checksum_file = dist / "SHA256SUMS"
    distributions = []
    for line in checksum_file.read_text().splitlines():
        expected, name = line.split(maxsplit=1)
        name = name.removeprefix("*")
        if Path(name).name != name or sha256(dist / name) != expected:
            raise ValueError(f"distribution checksum mismatch: {name}")
        distributions.append(dist / name)
    expected_names = {
        f"GenosArc_W512_v{version}_GitHub_source.zip",
        f"genosarc_w512-{version}-py3-none-any.whl",
        f"genosarc_w512-{version}.tar.gz",
    }
    if {path.name for path in distributions} != expected_names:
        raise ValueError("expected exactly the source ZIP, wheel and sdist")
    with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for path, relative in repository:
            archive.write(path, prefix + "repository-files/" + relative)
        for path in [*distributions, checksum_file]:
            archive.write(path, prefix + "release-assets/" + path.name)
        archive.write(source / "docs/GITHUB_UPLOAD.zh-CN.md", prefix + "UPLOAD_TO_GITHUB_zh-CN.md")
        archive.write(source / "docs/RELEASE_NOTES.md", prefix + "RELEASE_NOTES.md")
    print(json.dumps(dict(zip=str(output), repository_files=len(repository),
                          release_assets=len(distributions) + 1, bytes=output.stat().st_size,
                          sha256=sha256(output)), indent=2))


if __name__ == "__main__":
    main()
