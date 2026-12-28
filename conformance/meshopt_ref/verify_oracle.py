#!/usr/bin/env python3
"""Differential oracle for blood-meshopt vs compiled zeux/meshoptimizer (scalar)."""
from pathlib import Path
import argparse
import json
import os
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile

IGNORE_PATTERNS = (
    ".git",
    "conformance",
    "bench",
    "*_bench.blood",
    ".github",
    ".blood",
    ".blood*",
    "build",
    "__pycache__",
    "*.pyc",
    "*.o",
    "*.a",
    "*.wasm",
    "conformance-report.json",
)

VALID_CODEC_ERROR_TAGS = frozenset(
    {
        "InvalidHeader",
        "UnsupportedVersion",
        "InvalidArgument",
        "Truncated",
        "TrailingData",
        "BufferOverflow",
        "InvalidData",
    }
)

EXPECTED_FIFO_REJECT_MESSAGES = frozenset(
    {
        "edge FIFO reference before entry was written",
        "vertex FIFO reference before entry was written",
    }
)


def detect_repo_slug(repo_root: Path) -> str:
    try:
        r = subprocess.run(
            ["git", "-C", str(repo_root), "config", "--get", "remote.origin.url"],
            capture_output=True,
            text=True,
        )
        if r.returncode == 0:
            url = r.stdout.strip().removesuffix(".git")
            for sep in ("github.com/", "github.com:"):
                if sep in url:
                    return url.split(sep, 1)[1]
    except (OSError, subprocess.SubprocessError):
        pass
    return "TON14/blood-meshopt"


def detect_git_commit(repo_root: Path) -> str:
    try:
        r = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
        )
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


def detect_blood_version() -> str:
    try:
        r = subprocess.run(["blood", "--version"], capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


def sync_and_build_cli(repo_root: Path, cli_app_src: Path, cli_ws: Path) -> Path:
    meshopt_dst = cli_ws / "meshopt"
    app_dst = cli_ws / "app"
    cli_bin = cli_ws / "build" / "meshopt_cli"

    if meshopt_dst.exists():
        shutil.rmtree(meshopt_dst)
    if app_dst.exists():
        shutil.rmtree(app_dst)
    cli_bin.parent.mkdir(parents=True, exist_ok=True)

    shutil.copytree(repo_root, meshopt_dst, ignore=shutil.ignore_patterns(*IGNORE_PATTERNS))
    shutil.copytree(cli_app_src, app_dst)
    lock_src = repo_root / "package.lock"
    if lock_src.is_file():
        shutil.copy2(lock_src, cli_ws / "package.lock")
    pkg_p = meshopt_dst / "package.blood"
    pkg_txt = pkg_p.read_text(encoding="utf-8")
    m = re.search(r'^\s*toolchain:\s*"([^"]+)"\s*\n', pkg_txt, re.M)
    tc_line = f'    toolchain: "{m.group(1)}"\n' if m else ""
    if m:
        pkg_p.write_text(pkg_txt[:m.start()] + pkg_txt[m.end():], encoding="utf-8")
    (cli_ws / "workspace.blood").write_text(
        f'Workspace {{\n    members: ["meshopt", "app"]\n{tc_line}}}\n',
        encoding="utf-8",
    )

    r = subprocess.run(
        ["blood", "build", "--release", "-o", str(cli_bin)],
        cwd=app_dst,
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        print("BLOOD BUILD FAILED:\n", r.stdout, r.stderr, file=sys.stderr)
        raise RuntimeError(f"blood build meshopt_cli failed with rc={r.returncode}")
    print(f"Built {cli_bin} OK", file=sys.stderr)
    return cli_bin


def parse_batch_line(line: str, expected_idx: int) -> tuple[bool, str]:
    """Validate and parse one `meshopt_cli batch` line.

    Returns (is_ok, payload) where payload is byte length string on OK or codec error tag on ERR.
    Raises RuntimeError on malformed lines, index mismatches, or harness/IO error tags.
    """
    parts = line.split(" ")
    if len(parts) != 3 or parts[0] not in ("OK", "ERR"):
        raise RuntimeError(f"malformed batch output line at idx={expected_idx}: {line!r}")
    status, idx_s, payload = parts
    try:
        idx = int(idx_s)
    except ValueError as exc:
        raise RuntimeError(f"non-integer batch idx at {expected_idx}: {line!r}") from exc
    if idx != expected_idx:
        raise RuntimeError(f"batch idx mismatch: expected {expected_idx}, got {idx} ({line!r})")
    if status == "OK":
        if not payload.isdigit():
            raise RuntimeError(f"non-integer OK length at idx={expected_idx}: {line!r}")
        return True, payload
    if payload not in VALID_CODEC_ERROR_TAGS:
        raise RuntimeError(f"harness/non-codec error at idx={expected_idx}: {line!r}")
    return False, payload


def run_blood_batch(cli_bin: Path, cases: list[tuple], td: Path) -> list[tuple[bool, str, str]]:
    """cases: list of (mode, filter, count, stride, in_path, out_path)"""
    manifest = td / "manifest.tsv"
    lines = [f"{m}\t{f}\t{c}\t{s}\t{ip}\t{op}" for (m, f, c, s, ip, op) in cases]
    manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    r = subprocess.run([str(cli_bin), "batch", str(manifest)], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"meshopt_cli crashed rc={r.returncode}: {r.stdout} {r.stderr}")
    out_lines = [ln for ln in r.stdout.splitlines() if ln.strip()]
    if len(out_lines) != len(cases):
        raise RuntimeError(
            f"line count mismatch: got {len(out_lines)}, expected {len(cases)}\n{r.stdout[:500]}"
        )
    parsed: list[tuple[bool, str, str]] = []
    for i, line in enumerate(out_lines):
        is_ok, payload = parse_batch_line(line, i)
        parsed.append((is_ok, payload, line))
    return parsed


def run_blood_decode_detail(
    cli_bin: Path, mode: str, filt: str, count: int, stride: int, inp: Path, outp: Path
) -> str:
    r = subprocess.run(
        [str(cli_bin), "decode", mode, filt, str(count), str(stride), str(inp), str(outp)],
        capture_output=True,
        text=True,
    )
    return r.stdout.strip()


def run_cpp_decode(
    cpp_oracle: Path, mode: str, filt: str, count: int, stride: int, inp: Path, outp: Path
) -> tuple[bool, str]:
    r = subprocess.run(
        [str(cpp_oracle), "decode", mode, filt, str(count), str(stride), str(inp), str(outp)],
        capture_output=True,
        text=True,
    )
    return r.returncode == 0, r.stdout.strip()


def run_cpp_encode(cpp_oracle: Path, cmd: str, *args: object) -> None:
    r = subprocess.run(
        [str(cpp_oracle), cmd, *[str(a) for a in args]],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        raise RuntimeError(f"cpp encode failed {cmd} {args}: {r.stdout} {r.stderr}")


def make_suite_entry() -> dict:
    return {"total": 0, "passed": 0, "failed": 0, "skipped": 0, "false_accepts": 0, "details": []}


def finalize_totals(suites: dict) -> dict:
    keys = ("total", "passed", "failed", "skipped", "false_accepts")
    return {k: sum(int(s.get(k, 0)) for s in suites.values()) for k in keys}


def evaluate_status(suites: dict) -> tuple[str, list[str]]:
    reasons: list[str] = []
    for name, s in suites.items():
        if s.get("total", 0) == 0:
            reasons.append(f"suite '{name}' ran 0 cases")
        if s.get("failed", 0) > 0:
            reasons.append(f"suite '{name}' had {s['failed']} failure(s)")
        if s.get("false_accepts", 0) > 0:
            reasons.append(f"suite '{name}' had {s['false_accepts']} false accept(s)")
    fuzz = suites.get("fuzz", {})
    if fuzz.get("diff_checked", 0) == 0:
        reasons.append("suite 'fuzz' performed 0 differential cross-checks against C++ oracle")
    return ("PASS" if not reasons else "FAIL"), reasons


def format_markdown_summary(report: dict) -> str:
    lines = [
        "## blood-meshopt Conformance Report",
        "",
        f"- **Status:** **{report['overall_status']}**",
        f"- **Commit:** `{report['commit']}`",
        f"- **Blood toolchain:** `{report['blood_version']}`",
        "",
        "| Suite | Total | Passed | Failed | Skipped | False Accepts | Notes |",
        "|---|---:|---:|---:|---:|---:|---|",
    ]
    for name, s in report["suites"].items():
        notes = ""
        if name == "fuzz":
            notes = (
                f"crashes={s.get('crashes', 0)}, both_ok_diff={s.get('both_ok_diff', 0)}, "
                f"diff_checked={s.get('diff_checked', 0)}, "
                f"cpp_ok_blood_err={s.get('cpp_ok_blood_err', 0)}, "
                f"unexpected_cpp_ok_blood_err={s.get('unexpected_cpp_ok_blood_err', 0)}"
            )
        lines.append(
            f"| `{name}` | {s['total']} | {s['passed']} | {s['failed']} | "
            f"{s['skipped']} | {s['false_accepts']} | {notes} |"
        )
    t = report["totals"]
    lines.append(
        f"| **Total** | **{t['total']}** | **{t['passed']}** | **{t['failed']}** | "
        f"**{t['skipped']}** | **{t['false_accepts']}** | |"
    )

    if report.get("failure_reasons"):
        lines.extend(["", "### Failure Reasons", ""])
        for reason in report["failure_reasons"]:
            lines.append(f"- {reason}")

    detail_items = []
    for name, s in report["suites"].items():
        for d in s.get("details", [])[:20]:
            detail_items.append(f"- `{name}`: {d}")
    if detail_items:
        lines.extend(["", "### Notable Details", "", *detail_items])

    return "\n".join(lines) + "\n"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    default_repo = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(
        description="Run differential conformance suite for blood-meshopt against zeux/meshoptimizer."
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(os.environ.get("BLOOD_MESHOPT_REPO_ROOT", str(default_repo))),
        help="Path to blood-meshopt repository root (env: BLOOD_MESHOPT_REPO_ROOT).",
    )
    parser.add_argument(
        "--meshoptimizer-dir",
        type=Path,
        default=Path(os.environ["MESHOPTIMIZER_DIR"]) if os.environ.get("MESHOPTIMIZER_DIR") else None,
        help="Path to zeux/meshoptimizer checkout (env: MESHOPTIMIZER_DIR).",
    )
    parser.add_argument(
        "--samples-dir",
        type=Path,
        default=Path(os.environ["GLTF_SAMPLES_DIR"]) if os.environ.get("GLTF_SAMPLES_DIR") else None,
        help="Path to glTF-Sample-Assets checkout or its Models/ directory (env: GLTF_SAMPLES_DIR).",
    )
    parser.add_argument(
        "--oracle-bin",
        type=Path,
        default=Path(os.environ["MESHOPT_ORACLE_BIN"]) if os.environ.get("MESHOPT_ORACLE_BIN") else None,
        help="Path to compiled meshopt_oracle binary (env: MESHOPT_ORACLE_BIN).",
    )
    parser.add_argument(
        "--work-dir",
        type=Path,
        default=Path(os.environ["MESHOPT_WORK_DIR"]) if os.environ.get("MESHOPT_WORK_DIR") else None,
        help="Scratch directory for building CLI and temporary buffers (env: MESHOPT_WORK_DIR).",
    )
    parser.add_argument(
        "--pinned-commits",
        type=Path,
        default=None,
        help="Optional path to pinned-commits.json to embed in report metadata.",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=Path(os.environ["MESHOPT_REPORT_PATH"]) if os.environ.get("MESHOPT_REPORT_PATH") else None,
        help="Optional output path for JSON conformance report (env: MESHOPT_REPORT_PATH).",
    )
    parser.add_argument(
        "--summary",
        type=Path,
        default=Path(os.environ["MESHOPT_SUMMARY_PATH"]) if os.environ.get("MESHOPT_SUMMARY_PATH") else None,
        help="Optional output path for Markdown summary (env: MESHOPT_SUMMARY_PATH).",
    )
    return parser.parse_args(argv)


def run_suites(
    cli_bin: Path, cpp_oracle: Path, samples_root: Path, td: Path, expected_models: list[str]
) -> dict:
    rng = random.Random(20261227)
    suites = {
        "khronos": make_suite_entry(),
        "synth_vertex": make_suite_entry(),
        "synth_tri": make_suite_entry(),
        "synth_seq": make_suite_entry(),
        "filters": make_suite_entry(),
        "fuzz": {
            **make_suite_entry(),
            "blood_ok": 0,
            "blood_err": 0,
            "crashes": 0,
            "both_ok_diff": 0,
            "cpp_ok_blood_err": 0,
            "unexpected_cpp_ok_blood_err": 0,
            "diff_checked": 0,
        },
    }

    # ---- Suite A: ALL official Khronos glTF-Meshopt* bufferViews ----
    kh_cases = []
    kh_meta = []
    model_counts: dict[str, int] = {}
    idx = 0
    for d in sorted(samples_root.glob("*/glTF-Meshopt*")):
        for p in sorted(list(d.glob("*.gltf")) + list(d.glob("*.glb"))):
            if p.suffix == ".gltf":
                doc = json.loads(p.read_text(encoding="utf-8"))
                bufs = []
                for b in doc.get("buffers", []):
                    uri = b.get("uri")
                    bufs.append((p.parent / uri).read_bytes() if uri else b"")
            else:
                raise RuntimeError(f"unexpected glb {p}")
            model_name = p.relative_to(samples_root).parts[0]
            for bvi, bv in enumerate(doc.get("bufferViews", [])):
                ext = bv.get("extensions", {})
                mo = ext.get("KHR_meshopt_compression") or ext.get("EXT_meshopt_compression")
                if not mo:
                    continue
                off = mo.get("byteOffset", 0)
                ln = mo["byteLength"]
                mode = mo["mode"]
                filt = mo.get("filter", "NONE")
                count = mo["count"]
                stride = mo["byteStride"]
                inp = td / f"kh_{idx}.bin"
                cpp_out = td / f"kh_{idx}_cpp.bin"
                bl_out = td / f"kh_{idx}_bl.bin"
                inp.write_bytes(bufs[mo["buffer"]][off : off + ln])
                ok, msg = run_cpp_decode(cpp_oracle, mode, filt, count, stride, inp, cpp_out)
                if not ok:
                    raise RuntimeError(f"cpp failed on {p} bv[{bvi}]: {msg}")
                kh_cases.append((mode, filt, count, stride, inp, bl_out))
                kh_meta.append(
                    (f"{p.relative_to(samples_root)}#bv{bvi} ({mode}/{filt}/s={stride}/n={count})", cpp_out, bl_out)
                )
                model_counts[model_name] = model_counts.get(model_name, 0) + 1
                idx += 1

    missing_models = [m for m in expected_models if model_counts.get(m, 0) == 0]
    if missing_models:
        raise RuntimeError(
            f"expected Khronos sparse model(s) contributed 0 bufferViews: {missing_models} (seen={model_counts})"
        )

    suites["khronos"]["total"] = len(kh_cases)
    if kh_cases:
        bl_res = run_blood_batch(cli_bin, kh_cases, td)
        for (is_ok, _, raw_line), (label, cpp_out, bl_out) in zip(bl_res, kh_meta):
            if not is_ok:
                suites["khronos"]["failed"] += 1
                suites["khronos"]["details"].append(f"{label}: blood={raw_line}")
                continue
            gb = bl_out.read_bytes()
            gc = cpp_out.read_bytes()
            if gb == gc:
                suites["khronos"]["passed"] += 1
            else:
                suites["khronos"]["failed"] += 1
                first = next(
                    (i for i in range(min(len(gb), len(gc))) if gb[i] != gc[i]),
                    min(len(gb), len(gc)),
                )
                if first < min(len(gb), len(gc)):
                    suites["khronos"]["details"].append(
                        f"{label}: DIFF len={len(gb)}/{len(gc)} first={first} bl={gb[first]:02x} cpp={gc[first]:02x}"
                    )
                else:
                    suites["khronos"]["details"].append(f"{label}: DIFF len={len(gb)}/{len(gc)}")

    # ---- Suite B1: Synthetic vertex v0 & v1 ----
    sv_cases, sv_meta = [], []
    sv_idx = 0
    for ver in (0, 1):
        for level in (0, 2, 3):
            for stride in (4, 8, 12, 16, 20, 32, 64, 128, 256):
                counts = (
                    (0, 1, 2, 15, 16, 17, 65, 255, 256, 257)
                    if stride <= 32
                    else (0, 1, 16, 17, 65, 130)
                )
                for count in counts:
                    pat = sv_idx % 4
                    raw = bytearray(count * stride)
                    if pat == 0:
                        pass
                    elif pat == 1:
                        for i in range(count):
                            for k in range(0, stride, 4):
                                struct.pack_into("<I", raw, i * stride + k, (i * 7 + k * 13) & 0xffffffff)
                    elif pat == 2:
                        for i in range(count):
                            for k in range(0, stride, 4):
                                struct.pack_into(
                                    "<f",
                                    raw,
                                    i * stride + k,
                                    (i * 0.125 + k * 0.01) * (-1.0 if (i % 5 == 0) else 1.0),
                                )
                    else:
                        raw = bytearray(rng.randbytes(count * stride))
                    src_p = td / f"sv_raw_{sv_idx}.bin"
                    enc_p = td / f"sv_enc_{sv_idx}.bin"
                    bl_p = td / f"sv_bl_{sv_idx}.bin"
                    src_p.write_bytes(raw)
                    run_cpp_encode(cpp_oracle, "encode-vertex", ver, level, count, stride, src_p, enc_p)
                    sv_cases.append(("ATTRIBUTES", "NONE", count, stride, enc_p, bl_p))
                    sv_meta.append((f"v{ver}/l{level}/s={stride}/n={count}/p={pat}", bytes(raw), bl_p))
                    sv_idx += 1

    suites["synth_vertex"]["total"] = len(sv_cases)
    bl_res = run_blood_batch(cli_bin, sv_cases, td)
    for (is_ok, _, raw_line), (label, exp, bl_p) in zip(bl_res, sv_meta):
        if not is_ok:
            suites["synth_vertex"]["failed"] += 1
            suites["synth_vertex"]["details"].append(f"{label}: {raw_line}")
        elif bl_p.read_bytes() == exp:
            suites["synth_vertex"]["passed"] += 1
        else:
            suites["synth_vertex"]["failed"] += 1
            suites["synth_vertex"]["details"].append(f"{label}: byte mismatch")

    # ---- Suite B2: Synthetic triangles v0 & v1 ----
    st_cases, st_meta = [], []
    st_idx = 0
    for ver in (0, 1):
        for stride in (2, 4):
            patterns = [
                [],
                [0, 1, 2],
                [0, 1, 2, 2, 1, 3, 2, 3, 4, 4, 3, 5],
                [0, 1, 2, 3, 4, 5, 0, 1, 2, 6, 7, 8],
                [100, 101, 102, 102, 101, 103, 1000, 1001, 1002, 1002, 1001, 999, 1001, 1002, 1004],
            ]
            grid = []
            width = 16
            for y in range(width - 1):
                for x in range(width - 1):
                    a = y * width + x
                    grid.extend([a, a + 1, a + width, a + 1, a + width + 1, a + width])
            patterns.append(grid)

            high = 65000 if stride == 2 else 1_000_000_000
            soup = []
            mask = (1 << (8 * stride)) - 1
            for _ in range(120):
                base = rng.randint(0, high)
                soup.extend([base, (base + rng.randint(1, 50)) & mask, (base + rng.randint(1, 50)) & mask])
            patterns.append(soup)

            strip = [0, 1, 2]
            for k in range(3, 100):
                strip.extend([k - 2, k - 1, k])
            patterns.append(strip)

            for pi, idxs in enumerate(patterns):
                fmt = "<H" if stride == 2 else "<I"
                raw = b"".join(struct.pack(fmt, x & mask) for x in idxs)
                src_p = td / f"st_raw_{st_idx}.bin"
                enc_p = td / f"st_enc_{st_idx}.bin"
                cpp_p = td / f"st_cpp_{st_idx}.bin"
                bl_p = td / f"st_bl_{st_idx}.bin"
                src_p.write_bytes(raw)
                vcount = (max(idxs) + 1) if idxs else 1
                run_cpp_encode(cpp_oracle, "encode-tri", ver, len(idxs), stride, vcount, src_p, enc_p)
                ok, msg = run_cpp_decode(cpp_oracle, "TRIANGLES", "NONE", len(idxs), stride, enc_p, cpp_p)
                if not ok:
                    raise RuntimeError(f"cpp decode tri failed: {msg}")
                st_cases.append(("TRIANGLES", "NONE", len(idxs), stride, enc_p, bl_p))
                st_meta.append((f"tri_v{ver}/s={stride}/p={pi}/n={len(idxs)}", cpp_p.read_bytes(), bl_p))
                st_idx += 1

    suites["synth_tri"]["total"] = len(st_cases)
    bl_res = run_blood_batch(cli_bin, st_cases, td)
    for (is_ok, _, raw_line), (label, exp, bl_p) in zip(bl_res, st_meta):
        if not is_ok:
            suites["synth_tri"]["failed"] += 1
            suites["synth_tri"]["details"].append(f"{label}: {raw_line}")
        elif bl_p.read_bytes() == exp:
            suites["synth_tri"]["passed"] += 1
        else:
            suites["synth_tri"]["failed"] += 1
            suites["synth_tri"]["details"].append(f"{label}: byte mismatch")

    # ---- Suite B3: Synthetic index sequence v0 & v1 ----
    sq_cases, sq_meta = [], []
    sq_idx = 0
    for ver in (0, 1):
        for stride in (2, 4):
            mask = (1 << (8 * stride)) - 1
            seqs = [
                [],
                [0],
                [0, 1, 2, 3, 4, 5],
                [i if i % 2 == 0 else (10000 + i) for i in range(400)],
                [0, mask, 0, mask // 2, (mask // 2) + 1, 1],
                [rng.randint(0, mask) for _ in range(500)],
            ]
            for si, idxs in enumerate(seqs):
                fmt = "<H" if stride == 2 else "<I"
                raw = b"".join(struct.pack(fmt, x & mask) for x in idxs)
                src_p = td / f"sq_raw_{sq_idx}.bin"
                enc_p = td / f"sq_enc_{sq_idx}.bin"
                cpp_p = td / f"sq_cpp_{sq_idx}.bin"
                bl_p = td / f"sq_bl_{sq_idx}.bin"
                src_p.write_bytes(raw)
                vcount = (max(idxs) + 1) if idxs else 1
                run_cpp_encode(cpp_oracle, "encode-seq", ver, len(idxs), stride, vcount, src_p, enc_p)
                ok, msg = run_cpp_decode(cpp_oracle, "INDICES", "NONE", len(idxs), stride, enc_p, cpp_p)
                if not ok:
                    raise RuntimeError(f"cpp decode seq failed: {msg}")
                sq_cases.append(("INDICES", "NONE", len(idxs), stride, enc_p, bl_p))
                expect_raw = stride == 2 or si not in (4, 5)
                sq_meta.append(
                    (f"seq_v{ver}/s={stride}/p={si}/n={len(idxs)}", cpp_p.read_bytes(), raw if expect_raw else None, bl_p)
                )
                sq_idx += 1

    suites["synth_seq"]["total"] = len(sq_cases)
    bl_res = run_blood_batch(cli_bin, sq_cases, td)
    for (is_ok, _, raw_line), (label, exp_cpp, exp_raw, bl_p) in zip(bl_res, sq_meta):
        if not is_ok:
            suites["synth_seq"]["failed"] += 1
            suites["synth_seq"]["details"].append(f"{label}: {raw_line}")
        else:
            got = bl_p.read_bytes()
            if got != exp_cpp or (exp_raw is not None and got != exp_raw):
                suites["synth_seq"]["failed"] += 1
                suites["synth_seq"]["details"].append(
                    f"{label}: byte mismatch cpp={got == exp_cpp} raw={exp_raw is None or got == exp_raw}"
                )
            else:
                suites["synth_seq"]["passed"] += 1

    # ---- Suite C: All 4 filters across bit-widths K ----
    flt_cases, flt_meta = [], []
    flt_idx = 0

    def add_filter_case(label: str, filt: str, count: int, stride: int, raw_bytes: bytes) -> None:
        nonlocal flt_idx
        enc_p = td / f"flt_enc_{flt_idx}.bin"
        cpp_p = td / f"flt_cpp_{flt_idx}.bin"
        bl_p = td / f"flt_bl_{flt_idx}.bin"
        raw_p = td / f"flt_raw_{flt_idx}.bin"
        raw_p.write_bytes(raw_bytes)
        run_cpp_encode(cpp_oracle, "encode-vertex", 1, 2, count, stride, raw_p, enc_p)
        ok, msg = run_cpp_decode(cpp_oracle, "ATTRIBUTES", filt, count, stride, enc_p, cpp_p)
        if not ok:
            raise RuntimeError(f"cpp filter decode failed {label}: {msg}")
        flt_cases.append(("ATTRIBUTES", filt, count, stride, enc_p, bl_p))
        flt_meta.append((label, cpp_p.read_bytes(), bl_p))
        flt_idx += 1

    for stride in (4, 8):
        k_max = 8 if stride == 4 else 16
        fmt = "<4b" if stride == 4 else "<4h"
        for k in range(2, k_max + 1):
            mx = (1 << (k - 1)) - 1
            buf = bytearray()
            for _ in range(32):
                x = rng.randint(-mx, mx)
                y = rng.randint(-mx, mx)
                w = rng.randint(-mx, mx)
                buf.extend(struct.pack(fmt, x, y, mx, w))
            add_filter_case(f"OCT/s={stride}/K={k}", "OCTAHEDRAL", 32, stride, bytes(buf))

    for k in range(4, 17):
        mx = (1 << (k - 1)) - 1
        one_base = mx & ~3
        buf = bytearray()
        for j in range(32):
            mc = j & 3
            x = rng.randint(-mx, mx)
            y = rng.randint(-mx, mx)
            z = rng.randint(-mx, mx)
            buf.extend(struct.pack("<4h", x, y, z, one_base | mc))
        add_filter_case(f"QUAT/K={k}", "QUATERNION", 32, 8, bytes(buf))

    for stride in (4, 8, 12, 16):
        buf = bytearray()
        words = 64 * (stride // 4)
        for j in range(words):
            e = -100 + (j * 7) % 201
            m = (
                0
                if j == 0
                else (8388607 if j == 1 else (-8388608 if j == 2 else rng.randint(-8388608, 8388607)))
            )
            v = ((e & 0xff) << 24) | (m & 0xffffff)
            buf.extend(struct.pack("<I", v))
        add_filter_case(f"EXP/s={stride}", "EXPONENTIAL", 64, stride, bytes(buf))

    for stride in (4, 8):
        k_max = 8 if stride == 4 else 16
        fmt = "<BbbB" if stride == 4 else "<HhhH"
        for k in range(2, k_max + 1):
            mx = (1 << k) - 1
            a_hi = 1 << (k - 1)
            a_mask = a_hi - 1
            buf = bytearray()
            for _ in range(32):
                while True:
                    r = rng.randint(0, mx)
                    g = rng.randint(0, mx)
                    b = rng.randint(0, mx)
                    co = (r - b) >> 1
                    t = b + co
                    cg = (g - t) >> 1
                    y = t + cg
                    rr = y + co - cg
                    gg = y + cg
                    bb = y - co - cg
                    half = (1 << (k - 1)) - 1
                    if (
                        -half <= co <= half
                        and -half <= cg <= half
                        and 0 <= y <= mx
                        and 0 <= rr <= mx
                        and 0 <= gg <= mx
                        and 0 <= bb <= mx
                    ):
                        break
                a = a_hi | rng.randint(0, a_mask)
                buf.extend(struct.pack(fmt, y, co, cg, a))
            add_filter_case(f"COLOR/s={stride}/K={k}", "COLOR", 32, stride, bytes(buf))

    suites["filters"]["total"] = len(flt_cases)
    bl_res = run_blood_batch(cli_bin, flt_cases, td)
    for (is_ok, _, raw_line), (label, exp, bl_p) in zip(bl_res, flt_meta):
        if not is_ok:
            suites["filters"]["failed"] += 1
            suites["filters"]["details"].append(f"{label}: {raw_line}")
        elif bl_p.read_bytes() == exp:
            suites["filters"]["passed"] += 1
        else:
            suites["filters"]["failed"] += 1
            got = bl_p.read_bytes()
            first = next(
                (i for i in range(min(len(got), len(exp))) if got[i] != exp[i]),
                min(len(got), len(exp)),
            )
            if first < min(len(got), len(exp)):
                suites["filters"]["details"].append(
                    f"{label}: DIFF first={first} bl={got[first]:02x} cpp={exp[first]:02x}"
                )
            else:
                suites["filters"]["details"].append(f"{label}: DIFF len={len(got)}/{len(exp)}")

    # ---- Suite D: Malformed & mutation fuzzing (5,000 cases via fast batch) ----
    seeds = []
    for (m, f, c, s, ip, _) in kh_cases[:15] + sv_cases[:15] + st_cases[:15] + sq_cases[:15]:
        seeds.append((m, f, c, s, ip.read_bytes()))
    fuzz_cases, fuzz_meta = [], []
    fuzz_dir = td / "fuzz"
    fuzz_dir.mkdir(exist_ok=True)
    fuzz_out = td / "fuzz_out.bin"
    n_fuzz = 5000
    for i in range(n_fuzz):
        kind = i % 5
        is_bomb = False
        if kind < 3:
            m, f, c, s, base = rng.choice(seeds)
            b = bytearray(base)
            op = rng.randint(0, 4)
            if op == 0 and len(b) > 0:
                b = b[: rng.randint(0, len(b) - 1)]
            elif op == 1:
                b.extend(rng.randbytes(rng.randint(1, 20)))
            elif op == 2 and len(b) > 0:
                for _ in range(rng.randint(1, 4)):
                    pos = rng.randint(0, len(b) - 1)
                    b[pos] ^= rng.randint(1, 255)
            elif op == 3 and len(b) > 0:
                b[0] = rng.choice([0x00, 0xa0, 0xa1, 0xa2, 0xe0, 0xe1, 0xe2, 0xd0, 0xd1, 0xd2, 0xff])
            else:
                c = max(0, c + rng.choice([-3, -1, 1, 3]))
        elif kind == 3:
            m = rng.choice(["ATTRIBUTES", "TRIANGLES", "INDICES"])
            f = "NONE" if m != "ATTRIBUTES" else rng.choice(["NONE", "OCTAHEDRAL", "QUATERNION", "EXPONENTIAL", "COLOR"])
            s = rng.choice([2, 4, 8, 12]) if m == "ATTRIBUTES" else rng.choice([2, 4])
            c = rng.randint(0, 40)
            b = rng.randbytes(rng.randint(0, 128))
        else:
            is_bomb = True
            bomb = i % 6
            if bomb == 0:
                m, f, c, s, b = "ATTRIBUTES", "NONE", 1 << 60, 4, b"\xa1" + b"\x00" * 32
            elif bomb == 1:
                m, f, c, s, b = "TRIANGLES", "NONE", ((1 << 61) // 3) * 3, 4, b"\xe1" + b"\x00" * 20
            elif bomb == 2:
                m, f, c, s, b = "INDICES", "NONE", 1 << 62, 4, b"\xd1" + b"\x00" * 10
            elif bomb == 3:
                m, f, c, s, b = "ATTRIBUTES", "OCTAHEDRAL", 1, 12, b"\xa1" + b"\x00" * 32
            elif bomb == 4:
                m, f, c, s, b = "ATTRIBUTES", "QUATERNION", 1, 4, b"\xa1" + b"\x00" * 32
            else:
                m, f, c, s, b = "ATTRIBUTES", "NONE", 1, 0, b"\xa1" + b"\x00" * 32
        ip = fuzz_dir / f"f_{i}.bin"
        op = (fuzz_dir / f"o_{i}.bin") if i < 500 else fuzz_out
        ip.write_bytes(b)
        fuzz_cases.append((m, f, c, s, ip, op))
        fuzz_meta.append((m, f, c, s, ip, op, is_bomb))

    fuzz_suite = suites["fuzz"]
    fuzz_suite["total"] = n_fuzz
    diff_checked = 0
    for start in range(0, n_fuzz, 1000):
        chunk = fuzz_cases[start : start + 1000]
        bl_res = run_blood_batch(cli_bin, chunk, td)
        for j, (b_ok, payload, raw_line) in enumerate(bl_res):
            gi = start + j
            m, f, c, s, ip, op, is_bomb = fuzz_meta[gi]
            if b_ok:
                fuzz_suite["blood_ok"] += 1
                if is_bomb:
                    fuzz_suite["false_accepts"] += 1
                    fuzz_suite["details"].append(f"fuzz[{gi}] {m}/{f}/s={s}/n={c} bomb falsely accepted: {raw_line}")
            else:
                fuzz_suite["blood_err"] += 1

            if diff_checked < 250 and gi < 500 and gi % 5 < 3:
                if f == "NONE" and c >= 0 and (m != "TRIANGLES" or c % 3 == 0):
                    cpp_tmp = td / "fuzz_cpp.bin"
                    c_ok, c_msg = run_cpp_decode(cpp_oracle, m, f, c, s, ip, cpp_tmp)
                    diff_checked += 1
                    if b_ok and c_ok:
                        if op.read_bytes() != cpp_tmp.read_bytes():
                            fuzz_suite["both_ok_diff"] += 1
                            fuzz_suite["details"].append(f"fuzz[{gi}] {m}/s={s}/n={c} both OK but bytes differ")
                    elif b_ok and not c_ok:
                        fuzz_suite["false_accepts"] += 1
                        fuzz_suite["details"].append(
                            f"fuzz[{gi}] {m}/s={s}/n={c} blood OK but cpp ERR ({c_msg})"
                        )
                    elif c_ok and not b_ok:
                        fuzz_suite["cpp_ok_blood_err"] += 1
                        detail_msg = run_blood_decode_detail(cli_bin, m, f, c, s, ip, op)
                        detail_parts = detail_msg.split(" ", 3)
                        is_expected_fifo_reject = (
                            m == "TRIANGLES"
                            and payload == "InvalidData"
                            and len(detail_parts) == 4
                            and detail_parts[0] == "ERR"
                            and detail_parts[1] == "InvalidData"
                            and detail_parts[2].isdigit()
                            and detail_parts[3] in EXPECTED_FIFO_REJECT_MESSAGES
                        )
                        if not is_expected_fifo_reject:
                            fuzz_suite["unexpected_cpp_ok_blood_err"] += 1
                        fuzz_suite["details"].append(
                            f"fuzz[{gi}] {m}/s={s}/n={c} cpp OK but blood {detail_msg}"
                            + ("" if is_expected_fifo_reject else " [UNEXPECTED]")
                        )

    fuzz_suite["diff_checked"] = diff_checked
    fuzz_suite["failed"] = (
        fuzz_suite["crashes"]
        + fuzz_suite["both_ok_diff"]
        + fuzz_suite["false_accepts"]
        + fuzz_suite["unexpected_cpp_ok_blood_err"]
    )
    fuzz_suite["passed"] = fuzz_suite["total"] - fuzz_suite["failed"]
    return suites


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    repo_root = args.repo_root.resolve()
    cli_app_src = Path(__file__).resolve().parent / "blood_cli" / "app"

    if not args.meshoptimizer_dir:
        print("error: --meshoptimizer-dir (or MESHOPTIMIZER_DIR) is required", file=sys.stderr)
        return 2
    if not args.samples_dir:
        print("error: --samples-dir (or GLTF_SAMPLES_DIR) is required", file=sys.stderr)
        return 2

    meshoptimizer_dir = args.meshoptimizer_dir.resolve()
    samples_dir = args.samples_dir.resolve()
    samples_root = samples_dir / "Models" if (samples_dir / "Models").is_dir() else samples_dir
    oracle_bin = (args.oracle_bin or (meshoptimizer_dir / "meshopt_oracle")).resolve()

    if not repo_root.is_dir():
        print(f"error: repo root not found: {repo_root}", file=sys.stderr)
        return 2
    if not cli_app_src.is_dir():
        print(f"error: blood_cli app template not found: {cli_app_src}", file=sys.stderr)
        return 2
    if not meshoptimizer_dir.is_dir():
        print(f"error: meshoptimizer dir not found: {meshoptimizer_dir}", file=sys.stderr)
        return 2
    if not samples_root.is_dir():
        print(f"error: glTF samples dir not found: {samples_root}", file=sys.stderr)
        return 2
    if not oracle_bin.is_file():
        print(f"error: meshopt_oracle binary not found: {oracle_bin}", file=sys.stderr)
        return 2

    pinned_commits = {}
    pinned_path = args.pinned_commits
    if pinned_path is None:
        candidate = repo_root / "conformance" / "pinned-commits.json"
        if candidate.is_file():
            pinned_path = candidate
    if pinned_path and pinned_path.is_file():
        pinned_commits = json.loads(pinned_path.read_text(encoding="utf-8"))

    sparse_paths = (
        pinned_commits.get("upstreams", {}).get("glTF-Sample-Assets", {}).get("sparse_paths", [])
    )
    expected_models = [Path(sp).name for sp in sparse_paths]

    suites: dict = {}
    error_reason: str | None = None

    def execute_in(base_dir: Path) -> None:
        nonlocal suites
        cli_ws = base_dir / "blood_cli"
        cli_ws.mkdir(parents=True, exist_ok=True)
        scratch = base_dir / "scratch"
        if scratch.exists():
            shutil.rmtree(scratch)
        scratch.mkdir(parents=True, exist_ok=True)
        cli_bin = sync_and_build_cli(repo_root, cli_app_src, cli_ws)
        suites = run_suites(cli_bin, oracle_bin, samples_root, scratch, expected_models)

    try:
        if args.work_dir is not None:
            args.work_dir.mkdir(parents=True, exist_ok=True)
            execute_in(args.work_dir.resolve())
        else:
            with tempfile.TemporaryDirectory(prefix="meshopt_oracle_") as td_s:
                execute_in(Path(td_s))
    except Exception as exc:
        error_reason = str(exc)
        if not suites:
            suites = {
                "harness": {
                    "total": 0,
                    "passed": 0,
                    "failed": 1,
                    "skipped": 0,
                    "false_accepts": 0,
                    "details": [error_reason],
                }
            }

    overall_status, failure_reasons = evaluate_status(suites)
    if error_reason:
        overall_status = "FAIL"
        failure_reasons.insert(0, f"harness error: {error_reason}")

    report = {
        "repo": detect_repo_slug(repo_root),
        "commit": detect_git_commit(repo_root),
        "blood_version": detect_blood_version(),
        "pinned_commits": pinned_commits,
        "suites": suites,
        "totals": finalize_totals(suites),
        "overall_status": overall_status,
    }
    if failure_reasons:
        report["failure_reasons"] = failure_reasons

    rendered_json = json.dumps(report, indent=2) + "\n"
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(rendered_json, encoding="utf-8")
    if args.summary:
        args.summary.parent.mkdir(parents=True, exist_ok=True)
        with args.summary.open("a", encoding="utf-8") as sf:
            sf.write(format_markdown_summary(report))

    print(rendered_json, end="")
    if overall_status != "PASS":
        print(f"CONFORMANCE FAIL: {'; '.join(failure_reasons)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
