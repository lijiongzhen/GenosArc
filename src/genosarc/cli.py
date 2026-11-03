"""Command dispatcher for the GenosArc command-line interface."""

from __future__ import annotations

import sys

from . import __release__


COMMANDS = {
    "compress": ("genosarc.codec_commands", "compress_main"),
    "decompress": ("genosarc.codec_commands", "decompress_main"),
    "extract-region": ("genosarc.region_access", "main"),
    "verify": ("genosarc.verify", "main"),
    "roundtrip": ("genosarc.codec_commands", "roundtrip_main"),
    "build-chunk-index": ("genosarc.chunk_index", "main"),
    "build-global-index": ("genosarc.global_index", "main"),
    "inspect-archive": ("genosarc.inspect_format", "main_archive"),
    "validate-index": ("genosarc.inspect_format", "main_index"),
    "migrate-archive-v1": ("genosarc.migrate_archive", "main"),
    "prepare-cluster": ("genosarc.cluster_tools", "prepare_main"),
    "slice-fasta": ("genosarc.cluster_tools", "slice_main"),
    "save-source-layout": ("genosarc.source_layout", "save_main"),
    "assemble-fasta": ("genosarc.source_layout", "assemble_main"),
    "fingerprint-model": ("genosarc.cluster_tools", "fingerprint_model_main"),
    "check-runtime": ("genosarc.cluster_tools", "runtime_check_main"),
    "summarize-cluster": ("genosarc.cluster_tools", "summarize_main"),
    "summarize-acceptance": ("genosarc.acceptance", "main"),
}


def main() -> int:
    if len(sys.argv) == 2 and sys.argv[1] in {"-V", "--version"}:
        print(f"genosarc {__release__}")
        return 0
    if len(sys.argv) < 2 or sys.argv[1] in {"-h", "--help"}:
        commands = "\n".join(f"  {name}" for name in COMMANDS)
        print(f"usage: genosarc <command> [options]\n\ncommands:\n{commands}")
        return 0
    command = sys.argv[1]
    try:
        module_name, function_name = COMMANDS[command]
    except KeyError:
        raise SystemExit(f"unknown command {command!r}; use 'genosarc --help'")
    module = __import__(module_name, fromlist=[function_name])
    function = getattr(module, function_name)
    sys.argv = [f"genosarc {command}", *sys.argv[2:]]
    return int(function())


if __name__ == "__main__":
    raise SystemExit(main())
