#!/usr/bin/env python3
"""Replay the fixed 45-region plan on one C550 node (8 sequential GPU queues)."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time


def run_queue(gpu, queries, args):
    for q in queries:
        case = args.output/f'q{q["query_id"]:03d}'
        case.mkdir()
        command = [args.cli, 'extract-region', '--index', str(args.index.resolve()),
                   '--region', q['region_1based'], '--model', str(args.model.resolve()),
                   '--gpu-id', str(gpu), '--dtype', 'bf16', '--output', str(case/'extracted.fa'),
                   '--report', str(case/'cli_report.json')]
        (case/'command.json').write_text(json.dumps(command, indent=2)+'\n')
        started = time.perf_counter()
        with (case/'cli.log').open('w') as log:
            subprocess.run(command, check=True, timeout=q['timeout_seconds'], stdout=log, stderr=subprocess.STDOUT)
        elapsed = time.perf_counter()-started
        sequence = b''.join((case/'extracted.fa').read_bytes().splitlines()[1:])
        sha = hashlib.sha256(sequence).hexdigest()
        if len(sequence) != q['requested_bases'] or sha != q['expected_sequence_sha256']:
            raise ValueError(f'Sequence mismatch: {q["query_id"]}')
        report = json.loads((case/'cli_report.json').read_text())
        if report['decoded_reference_bases'] != q['expected_decoded_reference_bases']:
            raise ValueError(f'Access-unit coverage mismatch: {q["query_id"]}')
        (case/'verification.json').write_text(json.dumps({'exact_sequence': True, 'sequence_sha256': sha,
            'requested_bases': len(sequence), 'cli_process_wall_seconds': elapsed}, indent=2)+'\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--index', type=Path, required=True)
    parser.add_argument('--model', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--cli', default='genosarc')
    args = parser.parse_args()
    if subprocess.check_output([args.cli, '--version'], text=True).strip() != 'genosarc 1.0.0-rc5':
        raise SystemExit('Install the original rc5 wheel for C550 replay')
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=False)
    os.environ.update(ATTN_IMPLEMENTATION='sdpa', CUBLAS_WORKSPACE_CONFIG=':4096:8',
                      CUDA_DEVICE_MAX_CONNECTIONS='1', NVIDIA_TF32_OVERRIDE='0',
                      TORCH_ALLOW_TF32_CUBLAS_OVERRIDE='0')
    plan = json.loads((Path(__file__).resolve().parents[1]/'records/region_access/region_queries.json').read_text())
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(run_queue, gpu, [q for q in plan['queries'] if q['assigned_gpu'] == gpu], args)
                   for gpu in range(8)]
        for future in futures:
            future.result()
