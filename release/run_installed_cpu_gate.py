"""Run CPU acceptance against an installed wheel and an exact source export."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path


def digest(path):
    with path.open("rb") as handle:
        result = hashlib.sha256()
        for data in iter(lambda: handle.read(1024 * 1024), b""):
            result.update(data)
    return result.hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def run_command(command, log, cwd, timeout=600):
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    environment.update({
        "CUDA_VISIBLE_DEVICES": "", "PYTHONNOUSERSITE": "1",
        "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
    })
    with log.open("w") as stream:
        process = subprocess.Popen(
            command, cwd=cwd, env=environment, stdout=stream,
            stderr=subprocess.STDOUT, start_new_session=True,
        )
        try:
            return process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
            raise


def cli_checks(root, bundle):
    from genosarc.cli import COMMANDS

    work = root / "cli"
    work.mkdir()
    executable = Path(sys.executable).parent / "genosarc"
    commands = []

    def invoke(arguments):
        log = work / f"command_{len(commands):03d}.log"
        status = run_command([str(executable), *arguments], log, work, timeout=120)
        commands.append({"arguments": arguments, "status": status, "log": str(log)})
        if status:
            raise ValueError(f"installed CLI failed: {arguments}")
        return log

    version_log = invoke(["--version"])
    if version_log.read_text().strip() != "genosarc 1.0.0-rc5":
        raise ValueError("installed CLI version mismatch")
    invoke(["--help"])
    for command in COMMANDS:
        invoke([command, "--help"])
    side_input = work / "side_input.fa"
    side_bytes = b"\r\n>empty_first\r\n>side title  \nNnrY\r\n\n>empty_last"
    side_input.write_bytes(side_bytes)
    archive, restored = work / "side.gfarcb", work / "side_restored.fa"
    invoke(["compress", "--model", str(work / "unused-model"), "--input", str(side_input),
            "--output", str(archive), "--workers", "1", "--gpu-ids", "0"])
    invoke(["decompress", "--model", str(work / "unused-model"), "--archive", str(archive),
            "--output", str(restored), "--gpu-ids", "0"])
    invoke(["verify", "--archive", str(archive), "--structural-only",
            "--report", str(work / "side_verify.json")])
    if restored.read_bytes() != side_bytes:
        raise ValueError("installed side-only CLI changed original source bytes")

    raw = b"\r\n>empty_first\r\n>chr10 description  \nAcg\r\n\nTNRY\nws\r\n>empty_mid\n>chr2\r\nNN\nacgtn\r\n>empty_last"
    source, reference = work / "planning_source.fa", work / "reference.fa"
    source.write_bytes(raw)
    reference.write_bytes(raw)
    plan_root = work / "planned"
    invoke(["prepare-cluster", "--fasta", str(source), "--out-root", str(plan_root),
            "--chunk-size", "4", "--ranks", "3",
            "--expected-source-sha256", hashlib.sha256(raw).hexdigest()])
    plan = json.loads((plan_root / "chunk_manifest.json").read_text())
    for row in reversed(plan["rows"]):
        fragment = plan_root / row["chunk_fasta"]
        invoke(["slice-fasta", "--plan", str(plan_root / "chunk_manifest.json"),
                "--chunk-id", str(row["chunk_id"]), "--output", str(fragment)])
        decoded = plan_root / row["case_dir"] / "decoded.fa"
        decoded.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(fragment, decoded)
    source.unlink()
    (plan_root / "source_sequence_index.json").unlink()
    shutil.rmtree(plan_root / "chunks")
    assembled = work / "whole_genome_restored.fa"
    invoke(["assemble-fasta", "--layout", str(plan_root / "source_layout.json"),
            "--chunks-root", str(plan_root), "--output", str(assembled),
            "--reference", str(reference), "--report", str(work / "assembly.json")])
    if assembled.read_bytes() != reference.read_bytes():
        raise ValueError("installed source assembly CLI changed original bytes")
    empty_source = work / "all_empty.fa"
    empty_source.write_bytes(b">a\r\n>b")
    empty_bundle = work / "empty_bundle"
    invoke(["save-source-layout", "--input", str(empty_source), "--out-dir", str(empty_bundle)])
    invoke(["assemble-fasta", "--layout", str(empty_bundle / "source_layout.json"),
            "--chunks-root", str(empty_bundle), "--output", str(work / "all_empty_restored.fa"),
            "--reference", str(empty_source)])
    write_json(work / "commands.json", commands)
    return {"cli_commands_passed": len(commands), "model_inference_tested": False,
            "side_only_archive_roundtrip": True, "simulated_chunk_assembly": True,
            "source_removed_before_assembly": True, "whole_file_sha256": digest(assembled)}


def phase_main(context_path, phase, root):
    context = json.loads(context_path.read_text())
    bundle = Path(context["source_export"])
    # Only test drivers/references are added; production src is never on sys.path.
    sys.path.insert(0, str(bundle))
    os.environ["GENOSARC_CPU_GATE_CONTEXT"] = str(context_path)
    from validation.provenance import capture_provenance

    result = {"phase": phase, "complete": False}
    try:
        result["provenance_before"] = capture_provenance(bundle)
        if importlib.util.find_spec("torch") is not None:
            raise ValueError("CPU wheel acceptance environment unexpectedly contains torch")
        if phase == "unit":
            suite = unittest.defaultTestLoader.discover(str(bundle / "tests"))
            outcome = unittest.TextTestRunner(verbosity=2).run(suite)
            result.update({"tests_run": outcome.testsRun, "failures": len(outcome.failures),
                           "errors": len(outcome.errors), "skipped": len(outcome.skipped)})
            if not outcome.wasSuccessful() or outcome.testsRun < 58 or outcome.skipped:
                raise ValueError("installed-wheel unit test gate failed")
        elif phase == "fasta":
            from validation.fasta_boundaries.run_cpu_validation import main
            sys.argv = ["fasta-boundaries", "--out-root", str(root / "fasta_boundaries")]
            if main():
                raise ValueError("installed-wheel FASTA boundary gate failed")
        elif phase == "layout":
            from validation.source_layout.run_cpu_validation import main
            sys.argv = ["source-layout", "--out-root", str(root / "source_layout")]
            if main():
                raise ValueError("installed-wheel source layout gate failed")
        elif phase == "cli":
            result.update(cli_checks(root, bundle))
        result["provenance_after"] = capture_provenance(bundle)
        result["complete"] = True
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        import traceback
        traceback.print_exc()
    write_json(root / f"phase_{phase}.json", result)
    return 0 if result["complete"] else 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle")
    parser.add_argument("--wheel")
    parser.add_argument("--commit")
    parser.add_argument("--out-root", required=True)
    parser.add_argument("--context")
    parser.add_argument("--phase", choices=("unit", "fasta", "layout", "cli"))
    args = parser.parse_args()
    root = Path(args.out_root).resolve()
    if args.phase:
        if not args.context:
            parser.error("--phase requires --context")
        return phase_main(Path(args.context).resolve(), args.phase, root)
    if not all((args.bundle, args.wheel, args.commit)) or not re.fullmatch("[0-9a-f]{40}", args.commit):
        parser.error("--bundle, --wheel and a full --commit are required")
    root.mkdir(parents=True, exist_ok=False)
    (root / "logs").mkdir()
    context = {"source_export": str(Path(args.bundle).resolve()),
               "wheel": str(Path(args.wheel).resolve()), "source_commit": args.commit,
               "wheel_sha256": digest(Path(args.wheel))}
    context_path = root / "candidate_context.json"
    write_json(context_path, context)
    started = time.monotonic()
    result = {"format": "genosarc-installed-wheel-cpu-gate-v1", "complete": False,
              **context, "stages": [], "gpu_model_inference_tested": False,
              "python": sys.executable, "python_version": sys.version}
    try:
        status = run_command([sys.executable, "-m", "pip", "check"],
                             root / "logs/pip_check.log", root)
        if status:
            raise ValueError("installed environment fails pip check")
        for phase in ("unit", "fasta", "layout", "cli"):
            print(f"[CPU GATE] phase={phase}", flush=True)
            status = run_command(
                [sys.executable, "-I", str(Path(__file__).resolve()), "--context",
                 str(context_path), "--phase", phase, "--out-root", str(root)],
                root / "logs" / f"{phase}.log", root,
            )
            result["stages"].append({"phase": phase, "status": status})
            if status:
                raise ValueError(f"CPU acceptance phase failed: {phase}")
        sys.path.insert(0, context["source_export"])
        from validation.provenance import capture_provenance
        os.environ["GENOSARC_CPU_GATE_CONTEXT"] = str(context_path)
        result["artifact_provenance"] = capture_provenance(Path(context["source_export"]))
        from genosarc import __release__
        from genosarc.codec_commands import MODEL_REVISION, MODEL_ASSET_SET_SHA256
        result.update({
            "genosarc_release": __release__,
            "schema_lock_sha256": digest(Path(context["source_export"]) / "schemas/SCHEMA_LOCK.json"),
            "model": {"revision": MODEL_REVISION, "asset_set_sha256": MODEL_ASSET_SET_SHA256,
                      "assets_accessed_in_this_gate": False},
            "artifact_status": "local-candidate-cpu-accepted-gpu-pending",
        })
        result["complete"] = True
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    result["elapsed_seconds"] = time.monotonic() - started
    result["installed_distributions"] = sorted(
        [{"name": item.metadata["Name"], "version": item.version}
         for item in importlib.metadata.distributions()], key=lambda item: item["name"].lower()
    )
    write_json(root / "acceptance_status.json", result)
    print(json.dumps(result, indent=2))
    return 0 if result["complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
