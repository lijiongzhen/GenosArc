#!/usr/bin/env python3
"""Decode an original publication bundle and assemble the exact source FASTA."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(8*1024*1024), b''):
            h.update(block)
    return h.hexdigest()


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--bundle', type=Path, required=True)
    p.add_argument('--model', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--cli', default='genosarc')
    args = p.parse_args()
    root = args.bundle.resolve()
    index = json.loads((root/'whole_genome_coordinate_index.json').read_text())
    if subprocess.check_output([args.cli, '--version'], text=True).strip() != 'genosarc 1.0.0-rc5':
        raise SystemExit('Original C550 rc5 runtime required')
    if args.output.exists():
        raise SystemExit('Output already exists')
    os.environ.update(ATTN_IMPLEMENTATION='sdpa', CUBLAS_WORKSPACE_CONFIG=':4096:8',
                      CUDA_DEVICE_MAX_CONNECTIONS='1', NVIDIA_TF32_OVERRIDE='0',
                      TORCH_ALLOW_TF32_CUBLAS_OVERRIDE='0')
    for entry in index['archives']:
        archive = (root/entry['archive']).resolve()
        if not archive.is_relative_to(root) or digest(archive) != entry['archive_sha256']:
            raise ValueError('Unsafe archive path or SHA256 mismatch')
        output = archive.parent/'decoded.fa'
        if output.exists():
            raise FileExistsError(output)
        subprocess.run([args.cli, 'decompress', '--input', str(archive), '--output', str(output),
                        '--model', str(args.model.resolve()),
                        '--gpu-ids', '0,1,2,3,4,5,6,7', '--dtype', 'bf16',
                        '--deterministic', '--strict-deterministic'], check=True, timeout=14400)
    subprocess.run([args.cli, 'assemble-fasta', '--layout', str(root/'source_layout.json'),
                    '--chunks-root', str(root), '--output', str(args.output.resolve()),
                    '--report', str(args.output.resolve())+'.assembly.json'], check=True, timeout=1800)
    layout = json.loads((root/'source_layout.json').read_text())
    if args.output.stat().st_size != layout['source_bytes'] or digest(args.output) != layout['source_sha256']:
        raise ValueError('Assembled original FASTA fingerprint mismatch')
    print('PASS: original FASTA bytes and SHA256 restored')
