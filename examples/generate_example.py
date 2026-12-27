#!/usr/bin/env python3
"""Generate a synthetic recovery input long enough to exercise both profiles."""
import argparse
import random
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new FASTA file")
    args = parser.parse_args()
    generator = random.Random(512)
    sequence = "".join(generator.choice("ACGT") for _ in range(131072))
    sequence = sequence[:8192].lower() + sequence[8192:]
    with args.output.open("xb") as handle:
        handle.write(b">synthetic_one seeded recovery input  \r\n")
        for start in range(0, len(sequence), 80):
            handle.write(sequence[start:start + 80].encode("ascii") + b"\r\n")
        handle.write(b"NNNRYswkmBDHV\n>empty_record\n>synthetic_two\nAcGTNnTT")
    print(args.output)


if __name__ == "__main__":
    main()
