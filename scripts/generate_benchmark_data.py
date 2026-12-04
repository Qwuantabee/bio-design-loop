"""Generate deterministic synthetic benchmark data for bio-design-loop."""

from __future__ import annotations

import argparse
import csv
import logging
import random
from pathlib import Path

logger = logging.getLogger(__name__)

AMINO_ACIDS = "ACDEFGHIKLMNPQRSTVWY"
NUCLEOTIDES = "ACGT"


def _wrap_fasta(seq: str, width: int = 70) -> str:
    return "\n".join(seq[i : i + width] for i in range(0, len(seq), width))


def generate_protein_fasta(out_path: Path, rng: random.Random, length: int = 150) -> Path:
    """Write a realistic synthetic target protein FASTA (starting with Met)."""
    # Bias away from excessive rare residues while keeping valid 20-aa alphabet.
    body = "".join(rng.choice(AMINO_ACIDS) for _ in range(length - 1))
    seq = "M" + body
    content = f">target_scFv_v1 synthetic_antigen_binder length={length}\n{_wrap_fasta(seq)}\n"
    out_path.write_text(content, encoding="utf-8")
    return out_path


def generate_reference_fasta(out_path: Path, rng: random.Random) -> Path:
    """Write a synthetic two-contig reference FASTA (~50% GC)."""
    contigs = {
        "chr1": "".join(rng.choice(NUCLEOTIDES) for _ in range(4000)),
        "chr2": "".join(rng.choice(NUCLEOTIDES) for _ in range(4000)),
    }
    lines: list[str] = []
    for name, seq in contigs.items():
        lines.append(f">{name} synthetic_contig length={len(seq)}")
        lines.append(_wrap_fasta(seq))
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path


def generate_targets_bed(out_path: Path) -> Path:
    """Write a BED file of target intervals within the synthetic reference contigs."""
    rows = [
        ("chr1", 200, 800, "TARGET_LOCUS_1", 100, "+"),
        ("chr1", 1600, 2200, "TARGET_LOCUS_2", 100, "+"),
        ("chr2", 500, 1100, "TARGET_LOCUS_3", 100, "-"),
    ]
    lines = ["\t".join(str(col) for col in row) for row in rows]
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path


def generate_panning_counts(out_path: Path, rng: random.Random, n_clones: int = 24) -> Path:
    """Write a synthetic antibody panning count table across four selection rounds."""
    fieldnames = ["clone_id", "cdr3_aa", "round0", "round1", "round2", "round3"]
    with out_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for idx in range(1, n_clones + 1):
            cdr = "CAR" + "".join(rng.choice(AMINO_ACIDS) for _ in range(9)) + "FDYW"
            r0 = rng.randint(40, 120)
            if idx <= 4:
                # Strong binders showing consistent enrichment across rounds.
                r1 = int(r0 * rng.uniform(2.5, 3.5))
                r2 = int(r1 * rng.uniform(2.5, 3.5))
                r3 = int(r2 * rng.uniform(2.2, 3.0))
            elif idx <= 10:
                # Moderate binders.
                r1 = int(r0 * rng.uniform(1.1, 1.5))
                r2 = int(r1 * rng.uniform(1.0, 1.4))
                r3 = int(r2 * rng.uniform(0.9, 1.3))
            else:
                # Non-specific / depleting background clones.
                r1 = max(1, int(r0 * rng.uniform(0.4, 0.9)))
                r2 = max(1, int(r1 * rng.uniform(0.3, 0.8)))
                r3 = max(0, int(r2 * rng.uniform(0.2, 0.7)))
            writer.writerow(
                {
                    "clone_id": f"AB_{idx:03d}",
                    "cdr3_aa": cdr,
                    "round0": r0,
                    "round1": r1,
                    "round2": r2,
                    "round3": r3,
                }
            )
    return out_path


def generate_all(out_dir: Path, seed: int = 42) -> dict[str, Path]:
    """Generate all deterministic benchmark inputs inside out_dir."""
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    return {
        "protein_fasta": generate_protein_fasta(out_dir / "target_protein.fasta", rng),
        "reference_fasta": generate_reference_fasta(out_dir / "reference.fasta", rng),
        "targets_bed": generate_targets_bed(out_dir / "targets.bed"),
        "panning_counts": generate_panning_counts(out_dir / "panning_counts.csv", rng),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate benchmark data for bio-design-loop.")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("data"),
        help="Output directory for synthetic benchmark files (default: data)",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="Deterministic PRNG seed (default: 42)",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    paths = generate_all(args.out, seed=args.seed)
    for key, path in sorted(paths.items()):
        logger.info("Generated %s -> %s", key, path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
