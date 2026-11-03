"""Identify executed code separately from frozen test and source references."""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import site
import subprocess
import sys
import sysconfig
import zipfile
from pathlib import Path

import genosarc


CONTEXT_ENV = "GENOSARC_CPU_GATE_CONTEXT"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for data in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(data)
    return digest.hexdigest()


def capture_provenance(reference_root: Path) -> dict:
    package_root = Path(genosarc.__file__).resolve().parent
    executed = {
        path.relative_to(package_root).as_posix(): sha256_file(path)
        for path in sorted(package_root.rglob("*"))
        if path.is_file() and path.suffix in (".py", ".json")
    }
    result = {
        "executed_package_root": str(package_root),
        "executed_package_files_sha256": executed,
        "python_executable": sys.executable,
        "python_prefix": sys.prefix,
        "python_base_prefix": sys.base_prefix,
        "isolated_python": bool(sys.flags.isolated),
    }
    context_path = os.environ.get(CONTEXT_ENV)
    if context_path:
        context = json.loads(Path(context_path).read_text())
        wheel = Path(context["wheel"])
        purelib = Path(sysconfig.get_paths()["purelib"]).resolve()
        configuration = Path(sys.prefix) / "pyvenv.cfg"
        if (
            sys.prefix == sys.base_prefix
            or not package_root.is_relative_to(purelib)
            or site.ENABLE_USER_SITE
            or "include-system-site-packages = false" not in configuration.read_text()
            or os.environ.get("PYTHONPATH")
        ):
            raise ValueError("CPU acceptance requires an isolated wheel installation")
        if sha256_file(wheel) != context["wheel_sha256"]:
            raise ValueError("candidate wheel changed during CPU acceptance")
        if reference_root.resolve() != Path(context["source_export"]).resolve():
            raise ValueError("test references do not match the candidate source export")
        with zipfile.ZipFile(wheel) as archive:
            expected = {
                name.removeprefix("genosarc/"): hashlib.sha256(archive.read(name)).hexdigest()
                for name in archive.namelist()
                if name.startswith("genosarc/") and name.endswith((".py", ".json"))
            }
        if not expected or executed != expected:
            raise ValueError("installed GenosArc files differ from the candidate wheel")
        from packaging.requirements import Requirement
        locked_versions = {}
        requirements = reference_root / "environments/muxi-c550-rc5-requirements.txt"
        for line in requirements.read_text().splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            requirement = Requirement(line)
            observed = importlib.metadata.version(requirement.name)
            if not requirement.specifier.contains(observed, prereleases=True):
                raise ValueError(f"installed dependency differs from lock: {requirement}")
            locked_versions[requirement.name] = observed
        for relative, digest in expected.items():
            if sha256_file(reference_root / "src/genosarc" / relative) != digest:
                raise ValueError(f"wheel differs from candidate source: {relative}")
        for name, module in list(sys.modules.items()):
            if name == "genosarc" or name.startswith("genosarc."):
                origin = getattr(module, "__file__", None)
                if origin and not Path(origin).resolve().is_relative_to(package_root):
                    raise ValueError(f"production module loaded outside the wheel: {name}")
        result.update({
            "code_origin": "installed-wheel",
            "git_base_commit": context["source_commit"],
            "git_worktree_dirty": False,
            "wheel": str(wheel), "wheel_sha256": context["wheel_sha256"],
            "installed_distribution_version": importlib.metadata.version("genosarc"),
            "wheel_package_files_verified": len(expected),
            "locked_dependency_versions": locked_versions,
        })
    else:
        git = subprocess.run(
            ["git", "-C", str(reference_root), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=True,
        )
        status = subprocess.run(
            ["git", "-C", str(reference_root), "status", "--porcelain"],
            capture_output=True, text=True, check=True,
        )
        result.update({
            "code_origin": "source-worktree", "git_base_commit": git.stdout.strip(),
            "git_worktree_dirty": bool(status.stdout.strip()),
        })
    return result
