#!/usr/bin/env python3
"""Reproducible warm in-process benchmark suite for blood-meshopt (schema: blood-bench-v1).

Compares blood-meshopt (pure Blood, safe, bounds/overflow-checked, std.simd) against:
  - C++ zeux/meshoptimizer v1.3 SIMD (-O3 -march=x86-64-v3)
  - C++ zeux/meshoptimizer v1.3 scalar (-O3 -DMESHOPTIMIZER_NO_SIMD)
  - Pure-Blood warm in-process benchmark (`blood-meshopt` vs C++ `zeux/meshoptimizer v1.3` SIMD & scalar)
  - Blood WASM (wasm32-unknown-unknown --emit cdylib --release --opt z, 0 imports, raw/gzip size + V8 warm ms)

Verifies byte-exact SHA-256 output parity across every implementation.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
PINNED_PATH = REPO_ROOT / "conformance" / "pinned-commits.json"
WASM_CHECK = REPO_ROOT / "conformance" / "check_wasm_imports.py"

IGNORE_PATTERNS = (
    ".git", "conformance", "bench", "*_bench.blood", ".github", ".blood", ".blood*",
    "build", "__pycache__", "*.pyc", "*.o", "*.a", "*.wasm",
    "conformance-report.json", "benchmark-report.json",
)


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def run_json(cmd: list[str], cwd: Path | None = None) -> dict:
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=True)
    lines = [ln for ln in p.stdout.strip().splitlines() if ln.strip()]
    if not lines:
        raise RuntimeError(f"command produced empty stdout: {cmd}")
    return json.loads(lines[-1])


def ensure_meshoptimizer(path: Path, pinned: dict) -> None:
    spec = pinned["upstreams"]["meshoptimizer"]
    expected = spec["commit"]
    if (path / ".git").exists():
        r = subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip() == expected and (path / "src" / "vertexcodec.cpp").is_file():
            return
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True, exist_ok=True)
    for cmd in [
        ["git", "init", str(path)],
        ["git", "-C", str(path), "remote", "add", "origin", spec["url"]],
        ["git", "-C", str(path), "fetch", "--depth", "1", "origin", expected],
        ["git", "-C", str(path), "checkout", "--detach", "FETCH_HEAD"],
    ]:
        subprocess.run(cmd, check=True, capture_output=True, text=True)
    actual = subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    if actual != expected:
        raise RuntimeError(f"meshoptimizer HEAD mismatch: expected {expected}, got {actual}")


def build_cpp_bench(mo_dir: Path, out_bin: Path, scalar: bool) -> None:
    srcs = [
        SCRIPT_DIR / "c_bench.cpp",
        mo_dir / "src" / "vertexcodec.cpp",
        mo_dir / "src" / "indexcodec.cpp",
        mo_dir / "src" / "vertexfilter.cpp",
    ]
    flags = ["-O3", "-std=c++17", f"-I{mo_dir}"]
    if platform.machine() in ("x86_64", "AMD64"):
        flags.append("-march=x86-64-v3")
    if scalar:
        flags.append("-DMESHOPTIMIZER_NO_SIMD")
    subprocess.run(["g++", *flags, *[str(s) for s in srcs], "-o", str(out_bin)], check=True)


def write_staged_workspace(ws: Path, lib_dir: Path, member_name: str) -> None:
    """Hoist root-only `toolchain:` from member `package.blood` into `workspace.blood`."""
    pkg_p = lib_dir / "package.blood"
    txt = pkg_p.read_text(encoding="utf-8")
    m = re.search(r'^\s*toolchain:\s*"([^"]+)"\s*\n', txt, re.M)
    tc_line = f'    toolchain: "{m.group(1)}"\n' if m else ""
    if m:
        pkg_p.write_text(txt[:m.start()] + txt[m.end():], encoding="utf-8")
    (ws / "workspace.blood").write_text(
        f'Workspace {{\n    members: ["{lib_dir.name}", "{member_name}"]\n{tc_line}}}\n',
        encoding="utf-8",
    )


def build_blood_bench_cli(ws: Path) -> Path:
    pkg_dst = ws / "meshopt"
    cli_dst = ws / "app"
    shutil.copytree(REPO_ROOT, pkg_dst, ignore=shutil.ignore_patterns(*IGNORE_PATTERNS))
    shutil.copytree(SCRIPT_DIR / "blood_cli", cli_dst)
    if (REPO_ROOT / "package.lock").is_file():
        shutil.copy2(REPO_ROOT / "package.lock", ws / "package.lock")
    write_staged_workspace(ws, pkg_dst, "app")
    out_bin = ws / "meshopt_bench_cli"
    subprocess.run(["blood", "build", "--release", "-o", str(out_bin)], cwd=cli_dst, check=True)
    return out_bin


def build_wasm_smoke(ws: Path) -> dict:
    wasm_ws = ws / "wasm_ws"
    wasm_ws.mkdir(parents=True, exist_ok=True)
    shutil.copytree(REPO_ROOT, wasm_ws / "meshopt", ignore=shutil.ignore_patterns(*IGNORE_PATTERNS))
    shutil.copytree(REPO_ROOT / "conformance" / "wasm_smoke", wasm_ws / "wasm_smoke")
    if (REPO_ROOT / "package.lock").is_file():
        shutil.copy2(REPO_ROOT / "package.lock", wasm_ws / "package.lock")
    write_staged_workspace(wasm_ws, wasm_ws / "meshopt", "wasm_smoke")
    out_wasm = wasm_ws / "meshopt_smoke.wasm"
    subprocess.run(
        ["blood", "build", "meshopt_smoke", "--target", "wasm32-unknown-unknown", "--emit", "cdylib", "--release", "--opt", "z", "-o", str(out_wasm)],
        cwd=wasm_ws, check=True,
    )
    subprocess.run([sys.executable, str(WASM_CHECK), "--require-export", "meshopt_smoke_decode", str(out_wasm)], check=True)
    raw = out_wasm.read_bytes()
    return {
        "wasm_raw_bytes": len(raw),
        "wasm_gzip_bytes": len(gzip.compress(raw, compresslevel=9, mtime=0)),
        "wasm_imports": 0,
    }


def build_wasm_bench(ws: Path) -> Path:
    wasm_ws = ws / "wasm_bench_ws"
    wasm_ws.mkdir(parents=True, exist_ok=True)
    shutil.copytree(REPO_ROOT, wasm_ws / "meshopt", ignore=shutil.ignore_patterns(*IGNORE_PATTERNS))
    shutil.copytree(SCRIPT_DIR / "wasm_bench", wasm_ws / "wasm_bench")
    if (REPO_ROOT / "package.lock").is_file():
        shutil.copy2(REPO_ROOT / "package.lock", wasm_ws / "package.lock")
    write_staged_workspace(wasm_ws, wasm_ws / "meshopt", "wasm_bench")
    out_wasm = wasm_ws / "meshopt_bench.wasm"
    subprocess.run(
        ["blood", "build", "meshopt_wasm_bench", "--target", "wasm32-unknown-unknown", "--emit", "cdylib", "--release", "--opt", "z", "-o", str(out_wasm)],
        cwd=wasm_ws, check=True,
    )
    subprocess.run([sys.executable, str(WASM_CHECK), "--require-export", "wasm_decode_into", str(out_wasm)], check=True)
    return out_wasm


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch", action="store_true")
    ap.add_argument("--cache-dir", type=Path, default=REPO_ROOT / "conformance" / ".cache" / "upstreams")
    ap.add_argument("--meshoptimizer-dir", type=Path, default=None)
    ap.add_argument("--warmup", type=int, default=10)
    ap.add_argument("--iters", type=int, default=40)
    ap.add_argument("--report", type=Path, default=None)
    ap.add_argument("--summary", type=Path, default=None)
    args = ap.parse_args()

    pinned = json.loads(PINNED_PATH.read_text())
    mo_dir = args.meshoptimizer_dir.resolve() if args.meshoptimizer_dir else (args.cache_dir.resolve() / "meshoptimizer")
    if args.fetch:
        ensure_meshoptimizer(mo_dir, pinned)
    if not (mo_dir / "src" / "vertexcodec.cpp").is_file():
        print("error: pass --fetch or --meshoptimizer-dir", file=sys.stderr)
        return 2

    with tempfile.TemporaryDirectory(prefix="blood_meshopt_bench_") as td_s:
        td = Path(td_s)
        cpp_simd = td / "cpp_simd"
        cpp_scalar = td / "cpp_scalar"
        build_cpp_bench(mo_dir, cpp_simd, scalar=False)
        build_cpp_bench(mo_dir, cpp_scalar, scalar=True)
        blood_cli = build_blood_bench_cli(td / "b_ws")
        wasm_info = build_wasm_smoke(td)
        wasm_bench_bin = build_wasm_bench(td) if shutil.which("node") else None

        data_dir = td / "data"
        data_dir.mkdir()
        meta = run_json([str(cpp_simd), "gen", str(data_dir)])
        cases = [
            ("vertex_200k_v1", "ATTRIBUTES", meta["vertex_count"], meta["vertex_stride"], data_dir / "vertex_200k_v1.bin"),
            ("vertex_200k_v0", "ATTRIBUTES", meta["vertex_count"], meta["vertex_stride"], data_dir / "vertex_200k_v0.bin"),
            ("tris_600k", "TRIANGLES", meta["tris_count"], 4, data_dir / "tris_600k.bin"),
            ("seq_200k", "INDICES", meta["seq_count"], 4, data_dir / "seq_200k.bin"),
        ]

        results = []
        for case_name, mode, count, stride, inp in cases:
            digests = {}
            for impl_name, binary in [
                ("cpp_simd", cpp_simd),
                ("cpp_scalar", cpp_scalar),
                ("blood_release", blood_cli),
            ]:
                out_file = td / f"{case_name}_{impl_name}.bin"
                cmd = (
                    [str(binary), "bench", mode, str(count), str(stride), str(inp), str(out_file), str(args.warmup), str(args.iters)]
                    if impl_name.startswith("cpp_")
                    else [str(binary), mode, str(count), str(stride), str(inp), str(out_file), str(args.warmup), str(args.iters)]
                )
                r = run_json(cmd)
                d = sha256_file(out_file)
                digests[impl_name] = d
                results.append({
                    "case": case_name,
                    "impl": impl_name,
                    "median_ms": round(r["median_ms"], 4),
                    "p95_ms": round(r["p95_ms"], 4),
                    "throughput_mb_s": round(r["throughput_mb_s"], 2),
                    "peak_rss_kb": r.get("peak_rss_kb"),
                    "out_bytes": r["out_bytes"],
                    "output_sha256": d,
                })
            if wasm_bench_bin is not None:
                wr = run_json([
                    "node", str(SCRIPT_DIR / "wasm_bench.mjs"), str(wasm_bench_bin),
                    mode, str(count), str(stride), str(inp), str(max(2, args.warmup // 2)), str(max(5, args.iters // 2)),
                ])
                digests["blood_wasm_v8"] = wr["output_sha256"]
                results.append({
                    "case": case_name,
                    "impl": "blood_wasm_v8",
                    "median_ms": round(wr["median_ms"], 4),
                    "p95_ms": round(wr["p95_ms"], 4),
                    "throughput_mb_s": round(wr["throughput_mb_s"], 2),
                    "peak_rss_kb": None,
                    "out_bytes": wr["out_bytes"],
                    "output_sha256": wr["output_sha256"],
                })
            if len(set(digests.values())) != 1:
                raise RuntimeError(f"SHA-256 mismatch on {case_name}: {digests}")

        report = {
            "schema": "blood-bench-v1",
            "repo": "TON14/blood-meshopt",
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "host": {"platform": platform.platform(), "machine": platform.machine(), "cpus": os.cpu_count()},
            "wasm": wasm_info,
            "warmup": args.warmup,
            "iters": args.iters,
            "results": results,
        }

        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(report, indent=2) + "\n")

        lines = [
            "### blood-meshopt Warm In-Process Benchmark (`blood-bench-v1`)",
            "",
            "| Case | Impl | Median (ms) | p95 (ms) | Throughput (MB/s) | SHA-256 |",
            "|---|---|---:|---:|---:|---|",
        ]
        for row in results:
            lines.append(f"| `{row['case']}` | `{row['impl']}` | {row['median_ms']:.3f} | {row['p95_ms']:.3f} | {row['throughput_mb_s']:.1f} | `{row['output_sha256'][:12]}` |")
        lines.append("")
        lines.append(f"WASM zero-import cdylib: `{wasm_info['wasm_raw_bytes']}` B raw / `{wasm_info['wasm_gzip_bytes']}` B gzip-9 / `{wasm_info['wasm_imports']}` imports.")
        md = "\n".join(lines) + "\n"
        print(md)
        if args.summary:
            args.summary.parent.mkdir(parents=True, exist_ok=True)
            args.summary.write_text(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
