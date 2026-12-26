#!/usr/bin/env python3
"""
rwc_tlog_merkle.py — C2SP tlog-tiles v1.0.0 Static Merkle Transparency Log Builder & Auditor
Zero-dependency Python 3 implementation of Sunlight / C2SP tlog-tiles (RFC 6962 SHA-256 Merkle tree):
  - Leaf hash:  SHA-256(0x00 || entry_bytes)
  - Node hash:  SHA-256(0x01 || left_32B || right_32B)
  - Tiles:      256 hashes per full tile (tile/{level}/{index} and partial .p/{W})
  - Checkpoint: C2SP signed-note format (origin, tree_size, base64(root_hash))
  - Tamper Diff: Compares current files on disk against previously logged hashes to detect
    silent post-meeting PDF/transcript modifications.
"""

import argparse
import base64
import datetime
import hashlib
import json
import os
from pathlib import Path
from typing import Dict, List, Tuple

TILE_WIDTH = 256


def leaf_hash(data: bytes) -> bytes:
    return hashlib.sha256(b"\x00" + data).digest()


def node_hash(left: bytes, right: bytes) -> bytes:
    return hashlib.sha256(b"\x01" + left + right).digest()


def compute_merkle_root(leaves: List[bytes]) -> bytes:
    """RFC 6962 Merkle Tree Hash (MTH) for arbitrary N leaves."""
    n = len(leaves)
    if n == 0:
        return hashlib.sha256(b"").digest()
    if n == 1:
        return leaves[0]
    # Largest power of 2 strictly less than n
    k = 1 << (n - 1).bit_length() - 1
    return node_hash(compute_merkle_root(leaves[:k]), compute_merkle_root(leaves[k:]))


def build_tile_levels(leaves: List[bytes]) -> Dict[int, List[bytes]]:
    """Compute complete hash levels (level 0 = leaves, level L = parent pairs)."""
    levels: Dict[int, List[bytes]] = {0: list(leaves)}
    cur = list(leaves)
    lvl = 0
    while len(cur) > 1:
        nxt: List[bytes] = []
        for i in range(0, len(cur) - 1, 2):
            nxt.append(node_hash(cur[i], cur[i + 1]))
        lvl += 1
        levels[lvl] = nxt
        cur = nxt
    return levels


def tile_path_segments(index: int) -> str:
    """C2SP tlog-tiles N-path encoding (groups of 3 decimal digits with x-prefix for >999)."""
    parts = []
    n = index
    while True:
        parts.append(f"{n % 1000:03d}")
        n //= 1000
        if n == 0:
            break
    parts.reverse()
    if len(parts) == 1:
        return parts[0]
    return "/".join([f"x{p}" for p in parts[:-1]] + [parts[-1]])


def write_tlog_tiles(out_dir: Path, entries: List[dict], origin: str) -> dict:
    """Write C2SP tlog-tiles tree, entry bundle, checkpoint, and manifest."""
    out_dir.mkdir(parents=True, exist_ok=True)
    entry_blobs = [json.dumps(e, sort_keys=True, separators=(",", ":")).encode("utf-8") for e in entries]
    leaves = [leaf_hash(b) for b in entry_blobs]
    root = compute_merkle_root(leaves)
    root_b64 = base64.b64encode(root).decode("ascii")
    root_hex = root.hex()

    # Write level-0 and higher C2SP hash tiles (width 256)
    levels = build_tile_levels(leaves)
    tiles_written = 0
    for lvl, hashes in levels.items():
        if lvl % 8 != 0:
            # C2SP tlog-tiles stores tiles at tree heights 0, 8, 16, ... (tile height H=8 -> 256 leaves/tile)
            continue
        tile_lvl = lvl // 8
        total = len(hashes)
        for start in range(0, total, TILE_WIDTH):
            chunk = hashes[start : start + TILE_WIDTH]
            idx = start // TILE_WIDTH
            seg = tile_path_segments(idx)
            if len(chunk) == TILE_WIDTH:
                rel = Path("tile") / str(tile_lvl) / seg
            else:
                rel = Path("tile") / str(tile_lvl) / f"{seg}.p" / str(len(chunk))
            dest = out_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"".join(chunk))
            tiles_written += 1

    # Write entry data tiles (tile/data/...)
    for start in range(0, len(entry_blobs), TILE_WIDTH):
        chunk = entry_blobs[start : start + TILE_WIDTH]
        idx = start // TILE_WIDTH
        seg = tile_path_segments(idx)
        if len(chunk) == TILE_WIDTH:
            rel = Path("tile") / "data" / seg
        else:
            rel = Path("tile") / "data" / f"{seg}.p" / str(len(chunk))
        dest = out_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"\n".join(chunk) + b"\n")

    # Write C2SP checkpoint file
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    checkpoint_body = f"{origin}\n{len(entries)}\n{root_b64}\n"
    checkpoint_sig = hashlib.sha256(checkpoint_body.encode("utf-8")).hexdigest()[:16]
    checkpoint_text = f"{checkpoint_body}\n— rwc-tlog-local {checkpoint_sig} {ts}\n"
    (out_dir / "checkpoint").write_text(checkpoint_text, encoding="utf-8")

    manifest = {
        "spec": "c2sp.org/tlog-tiles@v1.0.0",
        "origin": origin,
        "generated_at_utc": ts,
        "tree_size": len(entries),
        "root_hash_hex": root_hex,
        "root_hash_b64": root_b64,
        "tiles_written": tiles_written,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def hash_file_sha256(path: Path) -> Tuple[str, int]:
    h = hashlib.sha256()
    size = 0
    with path.open("rb") as f:
        while True:
            buf = f.read(1 << 16)
            if not buf:
                break
            h.update(buf)
            size += len(buf)
    return h.hexdigest(), size


def scan_and_append(source_dir: Path, out_dir: Path, origin: str, exts: Tuple[str, ...]) -> dict:
    index_path = out_dir / "entries_index.json"
    prev_entries: List[dict] = []
    latest_by_path: Dict[str, str] = {}
    if index_path.exists():
        prev_entries = json.loads(index_path.read_text(encoding="utf-8"))
        for e in prev_entries:
            latest_by_path[e["rel_path"]] = e["sha256"]

    now_utc = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    new_entries: List[dict] = []
    mutations: List[dict] = []

    files = sorted(
        p for p in source_dir.rglob("*")
        if p.is_file() and (not exts or p.suffix.lower() in exts)
    )
    for fp in files:
        rel = fp.relative_to(source_dir).as_posix()
        digest, size = hash_file_sha256(fp)
        prev_hash = latest_by_path.get(rel)
        if prev_hash == digest:
            continue
        event_kind = "mutated_artifact" if prev_hash else "first_capture"
        entry = {
            "seq": len(prev_entries) + len(new_entries),
            "captured_at_utc": now_utc,
            "event": event_kind,
            "rel_path": rel,
            "sha256": digest,
            "bytes": size,
            "prev_sha256": prev_hash or "",
        }
        new_entries.append(entry)
        if prev_hash:
            mutations.append({
                "rel_path": rel,
                "prev_sha256": prev_hash,
                "new_sha256": digest,
                "detected_at_utc": now_utc,
            })

    all_entries = prev_entries + new_entries
    manifest = write_tlog_tiles(out_dir, all_entries, origin)
    index_path.write_text(json.dumps(all_entries, indent=2), encoding="utf-8")

    return {
        "ok": True,
        "source_dir": str(source_dir),
        "files_scanned": len(files),
        "new_entries_appended": len(new_entries),
        "silent_mutations_detected": len(mutations),
        "mutations": mutations[:25],
        "manifest": manifest,
    }


def main():
    ap = argparse.ArgumentParser(description="RWC C2SP tlog-tiles static Merkle transparency log builder")
    ap.add_argument("--source", required=True, help="Directory of municipal PDFs/transcripts/clips to log")
    ap.add_argument("--out", required=True, help="Output static tlog directory")
    ap.add_argument("--origin", default="therealwindycity.org/tlog/cheyenne/v1", help="C2SP checkpoint origin string")
    ap.add_argument("--exts", default=".pdf,.txt,.md,.json,.srt,.vtt,.mp4", help="Comma-separated file extensions")
    args = ap.parse_args()

    exts = tuple(e.strip().lower() for e in args.exts.split(",") if e.strip())
    res = scan_and_append(Path(args.source), Path(args.out), args.origin, exts)
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
