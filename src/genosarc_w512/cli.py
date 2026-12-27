"""Portable launch and integrity checks around the unchanged manuscript codecs."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import signal
import struct
import subprocess
import sys
import time
from pathlib import Path

from . import __version__

ROOT = Path(__file__).resolve().parent
MAGIC = b"GENOSARC_FULL_FASTA_ROLLING_ASSIGNED_P4_V1\n"
PROFILES = {"genos12b": 4608, "genos10b": 768}
GPU_IDS = "0,1,2,3,4,5,6,7"
PORTABLE_MARKER = "portable/portable_codec.py"


def archive_mode(header):
    return "portable" if PORTABLE_MARKER in header.get("implementation_fingerprint", {}) else "manuscript"


def gpu_list(value):
    values = value.split(",")
    if not values or any(not item.isdigit() for item in values) or len(set(values)) != len(values):
        raise ValueError("--gpu-ids must list unique numeric indices, such as 0 or 0,1")
    return values


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(4 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def read_header(path):
    path = Path(path)
    with path.open("rb") as handle:
        if handle.read(len(MAGIC)) != MAGIC:
            raise ValueError("unsupported archive: expected W512 .gfra1")
        raw = handle.read(8)
        if len(raw) != 8:
            raise ValueError("truncated archive header")
        length = struct.unpack("<Q", raw)[0]
        remaining = path.stat().st_size - len(MAGIC) - 8
        if not 0 < length <= min(remaining, 32 * 1024 * 1024):
            raise ValueError("invalid archive header length")
        header = json.loads(handle.read(length))
    if not isinstance(header, dict):
        raise ValueError("archive header must be an object")
    return header


def archive_profile(header):
    codec = header["codec"]
    fixed = dict(kv_window=512, block_size=512, warmup_bases=1024,
                 cdf_bits=12, device="cuda", side_compression="brotli_11",
                 temperature=1.0, cdf_tie_eps=0.0, deterministic=False,
                 strict_deterministic=False, base_token_ids=None)
    mode = archive_mode(header)
    if mode == "manuscript":
        fixed.update(workers=8, dtype="bf16", gpu_ids=GPU_IDS)
    elif (not isinstance(codec.get("per_gpu_batch"), int) or codec["per_gpu_batch"] <= 0
          or codec.get("dtype") not in ("bf16", "fp32")
          or codec.get("workers") != len(gpu_list(codec.get("gpu_ids", "")))):
        raise ValueError("invalid portable batch/GPU/precision configuration")
    if any(codec.get(key) != value for key, value in fixed.items()):
        raise ValueError("archive does not use a frozen manuscript W512 profile")
    for profile, batch in PROFILES.items():
        target = 16384 if profile == "genos10b" else None
        if (mode == "portable" or codec.get("per_gpu_batch") == batch) and codec.get("target_chain_bases") == target:
            if mode == "portable" and header.get("model_fingerprint") != model_assets(profile):
                continue
            return profile
    raise ValueError("unrecognized batch/chain strategy")


def check_release():
    manifest = json.loads((ROOT / "release_manifest.json").read_text())
    actual = {p.relative_to(ROOT).as_posix(): sha256(p) for p in ROOT.rglob("*")
              if p.is_file() and "__pycache__" not in p.parts
              and p.name != "release_manifest.json" and p.suffix != ".pyc"}
    expected = manifest["files_sha256"]
    changed = sorted(name for name in set(actual) | set(expected)
                     if actual.get(name) != expected.get(name))
    if manifest["version"] != __version__ or changed:
        raise ValueError("release contents changed: " + ", ".join(changed))
    return manifest


def model_assets(profile):
    return json.loads((ROOT / "models" / f"{profile}.json").read_text())["files"]


def check_model(profile, model, full=True):
    model = Path(model)
    expected = model_assets(profile)
    if full:
        actual = {p.name: dict(bytes=p.stat().st_size, sha256=sha256(p))
                  for p in model.iterdir() if p.is_file()
                  and p.suffix in (".json", ".safetensors", ".bin", ".model", ".py", ".txt")}
    else:
        actual = {"config.json": dict(bytes=(model / "config.json").stat().st_size,
                                      sha256=sha256(model / "config.json"))}
        expected = {"config.json": expected["config.json"]}
    different = sorted(name for name in set(actual) | set(expected)
                       if actual.get(name) != expected.get(name))
    if different:
        raise ValueError("model assets differ from manuscript: " + ", ".join(different))


def codec_command(action, profile, model, source, output, max_bytes, *, mode="manuscript",
                  batch=None, gpu_ids=None, dtype="bf16"):
    bundle = ROOT / "_vendor" / profile
    gpu_ids = gpu_ids or (GPU_IDS if mode == "manuscript" else "0")
    batch = batch if batch is not None else (PROFILES[profile] if mode == "manuscript" else 16)
    entry = bundle / "codec.py" if mode == "manuscript" else ROOT / "portable_codec.py"
    command = [sys.executable, "-u", str(entry), action,
               "--model", str(model), "--out-dir", str(output),
               "--workers", str(len(gpu_list(gpu_ids))), "--per-gpu-batch", str(batch),
               "--gpu-ids", gpu_ids, "--device", "cuda", "--dtype", dtype,
               "--max-input-bytes", str(max_bytes)]
    if mode == "portable":
        command += ["--profile", profile]
    if action == "decode":
        command += ["--archive", str(source)]
    else:
        command += ["--fasta", str(source), "--kv-window", "512", "--block-size", "512",
                    "--warmup-bases", "1024", "--cdf-bits", "12", "--temperature", "1",
                    "--cdf-tie-eps", "0", "--side-compression", "brotli_11",
                    "--progress-every-waves", "1" if profile == "genos12b" else "10",
                    "--trust-remote-code"]
        if profile == "genos10b":
            command += ["--target-chain-bases", "16384"]
        if action == "preflight":
            command += ["--report", str(output / "preflight.json")]
    return command


def execution_options(args, profile, header=None):
    mode = archive_mode(header) if header else (args.mode or "manuscript")
    if header and args.mode is not None and args.mode != mode:
        raise ValueError("requested mode differs from archive")
    saved = header["codec"] if header else {}
    defaults = dict(batch=PROFILES[profile], gpu_ids=GPU_IDS, dtype="bf16") if mode == "manuscript" \
        else dict(batch=16, gpu_ids=os.environ.get("CUDA_VISIBLE_DEVICES", "0"), dtype="bf16")
    saved_keys = dict(batch="per_gpu_batch", gpu_ids="gpu_ids", dtype="dtype")
    result = dict(mode=mode)
    for key, original_key in saved_keys.items():
        value = getattr(args, key)
        expected = saved.get(original_key, defaults[key])
        if value is None:
            value = expected
        elif (header or mode == "manuscript") and value != expected:
            raise ValueError(f"{key} must equal {expected}; portable encode options do not alter existing archives")
        result[key] = value
    if result["batch"] <= 0:
        raise ValueError("--batch must be positive")
    gpu_list(result["gpu_ids"])
    return result


def stop_group(process):
    if process is None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()


def stream_process(command, environment, log):
    process = subprocess.Popen(command, env=environment, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, start_new_session=True,
                               text=True, errors="replace", bufsize=1)
    try:
        for line in process.stdout:
            log.write(line)
            log.flush()
            print(line, end="", flush=True)
        code = process.wait()
        if code:
            raise subprocess.CalledProcessError(code, command)
    finally:
        stop_group(process)
        if process.stdout:
            process.stdout.close()


def verify_source(source, decoded):
    if not source.is_file() or not decoded.is_file():
        raise FileNotFoundError("source/decoded FASTA missing for byte comparison")
    with source.open("rb") as first, decoded.open("rb") as second:
        while True:
            left, right = first.read(4 * 1024 * 1024), second.read(4 * 1024 * 1024)
            if left != right:
                raise ValueError("source and restored FASTA differ byte-for-byte")
            if not left:
                return True


def run_codec(args):
    check_release()
    source, output, model = args.input.resolve(), args.output.resolve(), args.model.resolve()
    if not source.is_file():
        raise FileNotFoundError(source)
    if output.exists():
        raise FileExistsError("output exists; choose a new directory: " + str(output))
    if args.command == "decode":
        header = read_header(source)
        profile = archive_profile(header)
        if args.profile and args.profile != profile:
            raise ValueError("requested profile differs from archive")
        if header.get("model_fingerprint") != model_assets(profile):
            raise ValueError("archive model fingerprint differs from this manuscript release")
        if args.verify_fasta and not args.verify_fasta.is_file():
            raise FileNotFoundError(args.verify_fasta)
    else:
        profile = args.profile
    options = execution_options(args, profile, header if args.command == "decode" else None)
    check_model(profile, model, full=args.command != "preflight")
    environment = dict(os.environ, GPU_IDS=options["gpu_ids"], CUDA_VISIBLE_DEVICES=options["gpu_ids"],
                       ATTN_IMPLEMENTATION="sdpa", TORCH_ALLOW_TF32_CUBLAS_OVERRIDE="0")
    for key, value in (("GPU_IDS", options["gpu_ids"]), ("CUDA_VISIBLE_DEVICES", options["gpu_ids"]),
                       ("ATTN_IMPLEMENTATION", "sdpa"),
                       ("PER_GPU_BATCH", str(options["batch"])), ("KV_WINDOW", "512")):
        if key in os.environ and os.environ[key] != value:
            if (options["mode"] == "portable" and key == "CUDA_VISIBLE_DEVICES"
                    and set(gpu_list(value)).issubset(gpu_list(os.environ[key]))):
                continue
            raise ValueError(f"frozen profile requires {key}={value}")
    bundle = ROOT / "_vendor" / profile
    compat = bundle / "lib/rolling/compat/hf_transformers452_torch_lt25"
    environment["PYTHONPATH"] = str(compat) + (os.pathsep + environment["PYTHONPATH"]
                                              if environment.get("PYTHONPATH") else "")
    launcher = ["bash", str(ROOT / "launch.sh")] if options["mode"] == "manuscript" else []
    if args.command != "preflight":
        if options["mode"] == "manuscript" and (not Path("/opt/maca").is_dir() or not shutil.which("mx-smi")):
            raise RuntimeError("use the validated eight-C550 MACA node; see docs/INSTALL.md")
        expected_runtime = None
        if args.command == "decode":
            expected_runtime = header["runtime"]
        elif options["mode"] == "manuscript":
            expected_runtime = json.loads((ROOT / "models" / f"{profile}.json").read_text())["runtime"]
        environment["GENOSARC_EXPECTED_RUNTIME"] = json.dumps(expected_runtime)
        probe = ("import json,os,torch,transformers; "
                 "assert transformers.__version__=='4.52.4', 'use Transformers 4.52.4'; "
                 "assert torch.cuda.is_available(), 'CUDA GPU is unavailable'; "
                 "assert torch.cuda.device_count()==len(os.environ['CUDA_VISIBLE_DEVICES'].split(',')), 'GPU count mismatch'; "
                 "a=dict(torch=torch.__version__,transformers=transformers.__version__,"
                 "device='cuda',attention=os.environ.get('ATTN_IMPLEMENTATION'),"
                 "cuda_visible_devices=os.environ.get('CUDA_VISIBLE_DEVICES'),"
                 "gpus=[torch.cuda.get_device_name(i) for i in range(torch.cuda.device_count())]); "
                 "e=json.loads(os.environ['GENOSARC_EXPECTED_RUNTIME']); "
                 "print(json.dumps(a)); assert e is None or a==e, 'runtime differs from archive/manuscript'")
        subprocess.run([*launcher, sys.executable, "-c", probe],
                       env=environment, check=True)
    output.mkdir(parents=True, exist_ok=False)
    (output / "release_manifest.json").write_bytes((ROOT / "release_manifest.json").read_bytes())
    command = codec_command(args.command, profile, model, source, output, args.max_input_bytes, **options)
    launch = command if args.command == "preflight" else [*launcher, *command]
    record = dict(version=__version__, profile=profile, action=args.command,
                  input=str(source), model=str(model), command=command, status="running", execution=options)
    (output / "launch.json").write_text(json.dumps(record, indent=2) + "\n")
    monitor = None
    monitor_log = None
    status = 1
    started = time.monotonic()
    try:
        with (output / f"{args.command}.log").open("x") as log:
            if args.command != "preflight":
                monitor_log = (output / "gpu_monitor.log").open("x")
                tool = "mx-smi" if options["mode"] == "manuscript" else "nvidia-smi"
                if shutil.which(tool):
                    monitor = subprocess.Popen(
                        [*launcher, "bash", "-c", 'while true; do date -Is; "$1" || true; sleep 10; done', "_", tool],
                        env=environment, stdout=monitor_log, stderr=subprocess.STDOUT,
                        start_new_session=True)
            stream_process(launch, environment, log)
        if args.command == "decode" and args.verify_fasta:
            verify_source(args.verify_fasta.resolve(), output / "decoded.fa")
            (output / "verification.json").write_text(json.dumps(dict(
                bytewise_cmp_ok=True, original_sha256=sha256(output / "decoded.fa")), indent=2) + "\n")
        status = 0
    finally:
        stop_group(monitor)
        if monitor_log:
            monitor_log.close()
        record.update(status="complete" if status == 0 else "failed",
                      launcher_elapsed_seconds=time.monotonic() - started)
        (output / "launch.json").write_text(json.dumps(record, indent=2) + "\n")
        (output / "run_status.txt").write_text(
            f"exit_code={status}\naction={args.command}\nprofile={profile}\n")
    return 0


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--version", action="version", version=__version__)
    commands = result.add_subparsers(dest="command", required=True)
    for action in ("encode", "decode", "preflight"):
        item = commands.add_parser(action)
        item.add_argument("input", type=Path)
        item.add_argument("output", type=Path, help="new output directory")
        item.add_argument("--model", type=Path, required=True, help="local manuscript checkpoint directory")
        item.add_argument("--profile", choices=PROFILES,
                          default=None if action == "decode" else "genos12b")
        item.add_argument("--mode", choices=("manuscript", "portable"),
                          help="default: frozen manuscript profile; decode auto-detects")
        item.add_argument("--batch", "--per-gpu-batch", type=int, help="portable encode: batch per GPU; default 16")
        item.add_argument("--gpu-ids", help="portable encode: visible numeric GPU IDs; default CUDA_VISIBLE_DEVICES or 0")
        item.add_argument("--dtype", choices=("bf16", "fp32"), help="portable encode precision; default bf16")
        item.add_argument("--max-input-bytes", type=int, default=4294967296)
        if action == "decode":
            item.add_argument("--verify-fasta", type=Path, help="optional original for bytewise comparison")
    commands.add_parser("check-release", help="verify the packaged source snapshot")
    item = commands.add_parser("check-model", help="hash checkpoint assets against the manuscript")
    item.add_argument("--profile", choices=PROFILES, required=True)
    item.add_argument("--model", type=Path, required=True)
    item = commands.add_parser("inspect", help="read archive metadata without decoding")
    item.add_argument("archive", type=Path)
    return result


def main(argv=None):
    args = parser().parse_args(argv)
    previous_term = signal.getsignal(signal.SIGTERM)
    def interrupted(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupted)
    try:
        if args.command == "check-release":
            value = check_release()
            print(json.dumps(dict(version=__version__, files_checked=len(value["files_sha256"]), status="ok")))
        elif args.command == "check-model":
            check_release()
            check_model(args.profile, args.model)
            print(json.dumps(dict(profile=args.profile, status="model_assets_match")))
        elif args.command == "inspect":
            header = read_header(args.archive)
            print(json.dumps(dict(profile=archive_profile(header), mode=archive_mode(header), metadata=header,
                                  note="Header only; payload integrity has not been verified"), indent=2))
        else:
            if args.max_input_bytes <= 0:
                raise ValueError("--max-input-bytes must be positive")
            return run_codec(args)
        return 0
    except KeyboardInterrupt:
        print("[ERROR] interrupted", file=sys.stderr)
        return 130
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1
    finally:
        signal.signal(signal.SIGTERM, previous_term)


if __name__ == "__main__":
    raise SystemExit(main())
