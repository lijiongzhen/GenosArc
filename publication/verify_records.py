#!/usr/bin/env python3
"""Check the published evidence and recompute manuscript summary metrics on CPU."""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import statistics

ROOT = Path(__file__).resolve().parent


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load(path):
    return json.loads(path.read_text())


def sha256(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for data in iter(lambda: f.read(8 * 1024 * 1024), b''):
            h.update(data)
    return h.hexdigest()


def percentile(values, p):
    values = sorted(values)
    position = (len(values) - 1) * p
    lo, hi = math.floor(position), math.ceil(position)
    return values[lo] + (values[hi] - values[lo]) * (position - lo)


def verify(root, assets=None):
    records = root/'records'
    checked = 0
    for line in (root/'SHA256SUMS').read_text().splitlines():
        expected, name = line.split('  ', 1)
        path = (root/name).resolve()
        require(path.is_relative_to(root.resolve()), f'unsafe manifest path: {name}')
        require(sha256(path) == expected, f'file hash mismatch: {name}')
        checked += 1
    inputs = load(records/'inputs/input_verification.json')
    full = load(records/'whole_genomes/summary.json')
    expected_bundle = {'hg38': 286492767, 'yao_paternal': 266107292, 'yao_maternal': 283320064}
    for row in full:
        dataset = row['dataset']
        require(row['total_bundle_bytes'] == expected_bundle[dataset], dataset+' bundle')
        require(row['total_bundle_bytes'] == row['total_archive_bytes'] +
                row['source_layout_bytes'] + row['coordinate_index_gzip_bytes'], dataset+' accounting')
        require(math.isclose(row['bundle_bits_per_sequence_base'],
                             8*row['total_bundle_bytes']/row['total_sequence_bases']), dataset+' bpb')
        require(row['source_sha256'] == inputs[dataset]['sha256'], dataset+' source hash')
        d = records/'whole_genomes'/dataset
        assembly = load(d/'whole_file_assembly.json')
        require(assembly['reference_bytes_equal'] and assembly['source_sha256'] ==
                assembly['restored_sha256'] == row['source_sha256'], dataset+' roundtrip')
        statuses = list((d/'worker_status').glob('*.status'))
        require(len(statuses) == 60, dataset+' worker count')
        for status in statuses:
            values = dict(line.split('=', 1) for line in status.read_text().splitlines() if '=' in line)
            require(values['status'] == '0', dataset+' worker failure')
        require(len(load(d/'whole_genome_coordinate_index.json')['archives']) == inputs[dataset]['chunks'],
                dataset+' chunk count')
    a40 = [load(records/f'a40/cases/high_gc_rep{n:02d}/result.json') for n in range(1, 4)]
    require(all(r['roundtrip_pass'] and r['configured_batch'] == 64 and r['workers'] == 1
                and r['input_sha256'] == r['restored_sha256'] for r in a40), 'A40 roundtrips')
    require([r['archive_bytes'] for r in a40] == [68548, 68544, 68548], 'A40 archive sizes')
    a40_summary = {key: {'mean': statistics.mean(r[key] for r in a40),
                         'sample_sd': statistics.stdev(r[key] for r in a40)}
                   for key in ['archive_bytes', 'archive_bpb', 'encode_wall_seconds', 'decode_wall_seconds']}
    plan = load(records/'region_access/region_queries.json')['queries']
    require(len(plan) == 45 and len({q['query_id'] for q in plan}) == 45, 'region plan')
    expected = {q['query_id']: q for q in plan}
    with (records/'region_access/region_access_queries.tsv').open(newline='') as f:
        rows = list(csv.DictReader(f, delimiter='\t'))
    require(len(rows) == 135 and len({(r['replicate'], r['query_id']) for r in rows}) == 135,
            '135 distinct query executions required')
    groups = {}
    for row in rows:
        rep, qid = int(row['replicate']), int(row['query_id'])
        q = expected[qid]
        require(rep in {1, 2, 3} and row['exact'] == 'True', 'query validation flag')
        result = load(records/f'region_access/replicate_{rep:02d}/queries/q{qid:03d}/result.json')
        report = load(records/f'region_access/replicate_{rep:02d}/queries/q{qid:03d}/cli_report.json')
        require(result['complete'] and result['exact'] and result['process_group_reaped'], 'query completion')
        require(row['sequence_sha256'] == result['sequence_sha256'] == q['expected_sequence_sha256']
                == report['sequence_sha256'], 'query sequence hash')
        require(row['output_fasta_sha256'] == result['output_fasta_sha256'], 'query FASTA hash')
        require(int(row['decoded_reference_bases']) == q['expected_decoded_reference_bases'], 'access unit coverage')
        require(math.isclose(float(row['access_amplification']),
                             int(row['decoded_reference_bases'])/int(row['requested_bases'])), 'amplification')
        category = row['category'] if row['category'].startswith('random_') else 'boundary'
        groups.setdefault(category, []).append(row)
    metrics = load(records/'region_access/manuscript_metrics.json')['groups']
    name_map = {f'random_{n}': label for n, label in
                [(1000, '1 kb'), (100000, '100 kb'), (1000000, '1 Mb'),
                 (2000000, '2 Mb'), (10000000, '10 Mb')]}
    region_summary = {}
    for category, values in groups.items():
        label = name_map.get(category, '1 Mb boundary cases')
        require(len(values) == metrics[label]['query_executions'], 'group count: '+category)
        region_summary[label] = {}
        for field in ['cli_process_wall_seconds', 'cli_internal_elapsed_sec',
                      'wave_decode_elapsed_sec', 'access_amplification']:
            numbers = [float(r[field]) for r in values]
            result = {name: percentile(numbers, p) for name, p in [('median', .5), ('p25', .25), ('p75', .75)]}
            for name, number in result.items():
                require(math.isclose(number, metrics[label][field][name], rel_tol=1e-12), label+' '+field)
            region_summary[label][field] = result
    baseline_sizes = {'MFCompress': 618463523, 'MBGC2': 632554591, 'NAF': 687747034,
                      'AGC': 694864113, 'xz': 722428304, 'bgzip': 795857328,
                      'gzip': 878968750, 'zstd': 906499632}
    with (records/'baselines/combined_practical_summary.tsv').open(newline='') as f:
        baselines = {r['tool']: r for r in csv.DictReader(f, delimiter='\t')}
    for tool, size in baseline_sizes.items():
        require(float(baselines[tool]['archive_bytes']) == size and baselines[tool]['roundtrip'] == 'true', tool)
        paths = sorted((records/'baselines'/tool).glob('**/metrics.tsv'))
        require(len(paths) == (3 if tool in {'AGC', 'MBGC2'} else 1), tool+' repetitions')
        sizes = []
        for path in paths:
            with path.open(newline='') as handle:
                raw = dict(csv.reader(handle, delimiter='\t'))
            require(raw['restored_sha256'] == inputs['hg38']['sha256'], tool+' restored hash')
            require(raw['roundtrip'] == 'true', tool+' raw result')
            sizes.append(int(raw['archive_bytes']))
        require(statistics.median(sizes) == size, tool+' median archive size')
    if assets:
        for item in load(root/'software/assets.json'):
            path = assets/item['name']
            require(path.stat().st_size == item['bytes'] and sha256(path) == item['sha256'], item['name'])
    return {'status': 'PASS', 'checked_manifest_files': checked, 'whole_genomes': 3,
            'successful_workers': 180, 'a40_technical_repetitions': 3,
            'a40_recomputed': a40_summary, 'distinct_regions': 45, 'query_executions': 135,
            'region_recomputed': region_summary, 'full_fasta_baselines': len(baseline_sizes),
            'gpu_experiments_rerun': False}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assets', type=Path, help='Optional downloaded release assets directory')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    report = verify(ROOT, args.assets)
    rendered = json.dumps(report, indent=2)+'\n'
    if args.output:
        args.output.write_text(rendered)
    print(rendered)
