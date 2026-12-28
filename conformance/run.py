#!/usr/bin/env python3
"""One-command conformance runner for blood-meshopt."""
from pathlib import Path
import argparse
import json
import shutil
import subprocess
import sys
import tempfile

SCRIPT_DIR = Path(__file__).resolve().parent
PINNED_PATH = SCRIPT_DIR / "pinned-commits.json"
ORACLE_SRC = SCRIPT_DIR / "meshopt_ref" / "meshopt_oracle.cpp"
VERIFY_SCRIPT = SCRIPT_DIR / "meshopt_ref" / "verify_oracle.py"


def run_cmd(cmd: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)


def detect_repo_slug(repo_root: Path) -> str:
    try:
        r = run_cmd(["git", "-C", str(repo_root), "config", "--get", "remote.origin.url"])
        if r.returncode == 0:
            url = r.stdout.strip().removesuffix(".git")
            for sep in ("github.com/", "github.com:"):
                if sep in url:
                    return url.split(sep, 1)[1]
    except (OSError, subprocess.SubprocessError):
        pass
    return "TON14/blood-meshopt"


def check_git_head(repo_dir: Path) -> str | None:
    if not (repo_dir / ".git").exists():
        return None
    try:
        r = run_cmd(["git", "-C", str(repo_dir), "rev-parse", "HEAD"])
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def detect_blood_version() -> str:
    try:
        r = run_cmd(["blood", "--version"])
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


def ensure_repo_commit(
    repo_dir: Path, url: str, commit: str, sparse_paths: list[str] | None = None
) -> None:
    current = check_git_head(repo_dir)
    if current == commit:
        if not sparse_paths or all((repo_dir / p).exists() for p in sparse_paths):
            print(f"Using cached {repo_dir.name} @ {commit[:12]}", file=sys.stderr)
            return

    if repo_dir.exists():
        shutil.rmtree(repo_dir)
    repo_dir.mkdir(parents=True, exist_ok=True)

    print(f"Fetching {repo_dir.name} ({url}) @ {commit[:12]}...", file=sys.stderr)
    steps: list[list[str]] = [
        ["git", "init", str(repo_dir)],
        ["git", "-C", str(repo_dir), "remote", "add", "origin", url],
    ]
    if sparse_paths:
        steps.extend(
            [
                ["git", "-C", str(repo_dir), "config", "core.sparseCheckout", "true"],
                ["git", "-C", str(repo_dir), "sparse-checkout", "init", "--cone"],
                ["git", "-C", str(repo_dir), "sparse-checkout", "set", *sparse_paths],
            ]
        )
    steps.extend(
        [
            ["git", "-C", str(repo_dir), "fetch", "--depth", "1", "--filter=blob:none", "origin", commit],
            ["git", "-C", str(repo_dir), "checkout", "--detach", "FETCH_HEAD"],
        ]
    )
    for cmd in steps:
        r = run_cmd(cmd)
        if r.returncode != 0:
            raise RuntimeError(
                f"command failed ({' '.join(cmd)}): rc={r.returncode}\n{r.stdout}\n{r.stderr}"
            )

    actual = check_git_head(repo_dir)
    if actual != commit:
        raise RuntimeError(f"HEAD mismatch in {repo_dir}: expected {commit}, got {actual}")


def compile_oracle(meshoptimizer_dir: Path, oracle_bin: Path) -> None:
    sources = [
        ORACLE_SRC,
        meshoptimizer_dir / "src" / "vertexcodec.cpp",
        meshoptimizer_dir / "src" / "indexcodec.cpp",
        meshoptimizer_dir / "src" / "vertexfilter.cpp",
    ]
    for src in sources:
        if not src.is_file():
            raise RuntimeError(f"missing oracle C++ source: {src}")

    oracle_bin.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "g++",
        "-O2",
        "-DMESHOPTIMIZER_NO_SIMD",
        f"-I{meshoptimizer_dir}",
        *[str(s) for s in sources],
        "-o",
        str(oracle_bin),
    ]
    print(f"Compiling meshopt_oracle -> {oracle_bin}", file=sys.stderr)
    r = run_cmd(cmd)
    if r.returncode != 0:
        raise RuntimeError(f"g++ compile failed rc={r.returncode}:\n{r.stdout}\n{r.stderr}")


def write_fallback_failure(
    repo_root: Path, report_path: Path | None, summary_path: Path | None, pinned: dict, reason: str
) -> None:
    report = {
        "repo": detect_repo_slug(repo_root),
        "commit": check_git_head(repo_root) or "unknown",
        "blood_version": detect_blood_version(),
        "pinned_commits": pinned,
        "suites": {
            "setup": {
                "total": 0,
                "passed": 0,
                "failed": 1,
                "skipped": 0,
                "false_accepts": 0,
                "details": [reason],
            }
        },
        "totals": {"total": 0, "passed": 0, "failed": 1, "skipped": 0, "false_accepts": 0},
        "overall_status": "FAIL",
        "failure_reasons": [reason],
    }
    if report_path:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if summary_path:
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        with summary_path.open("a", encoding="utf-8") as sf:
            sf.write(
                f"## blood-meshopt Conformance Report\n\n- **Status:** **FAIL**\n- **Error:** {reason}\n"
            )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    default_repo = SCRIPT_DIR.parent
    parser = argparse.ArgumentParser(
        description="Orchestrate pinned upstream fetch, oracle compile, and differential verification."
    )
    parser.add_argument("--repo-root", type=Path, default=default_repo)
    parser.add_argument("--fetch", action="store_true", help="Fetch pinned upstreams into --cache-dir.")
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=SCRIPT_DIR / ".cache" / "upstreams",
        help="Directory for fetched upstream checkouts.",
    )
    parser.add_argument(
        "--meshoptimizer-dir",
        type=Path,
        default=None,
        help="Use an existing zeux/meshoptimizer checkout (offline mode).",
    )
    parser.add_argument(
        "--samples-dir",
        type=Path,
        default=None,
        help="Use an existing glTF-Sample-Assets checkout or Models/ directory (offline mode).",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=default_repo / "conformance-report.json",
        help="Output path for JSON conformance report.",
    )
    parser.add_argument(
        "--summary",
        type=Path,
        default=None,
        help="Optional output path for Markdown summary table.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    pinned = json.loads(PINNED_PATH.read_text(encoding="utf-8"))
    upstreams = pinned["upstreams"]
    repo_root = args.repo_root.resolve()
    report_path = args.report.resolve() if args.report else None
    summary_path = args.summary.resolve() if args.summary else None

    try:
        if args.fetch:
            cache_dir = args.cache_dir.resolve()
            mo_spec = upstreams["meshoptimizer"]
            sa_spec = upstreams["glTF-Sample-Assets"]
            meshoptimizer_dir = (
                args.meshoptimizer_dir.resolve() if args.meshoptimizer_dir else (cache_dir / "meshoptimizer")
            )
            samples_dir = (
                args.samples_dir.resolve() if args.samples_dir else (cache_dir / "glTF-Sample-Assets")
            )
            if not args.meshoptimizer_dir:
                ensure_repo_commit(meshoptimizer_dir, mo_spec["url"], mo_spec["commit"])
            if not args.samples_dir:
                ensure_repo_commit(
                    samples_dir,
                    sa_spec["url"],
                    sa_spec["commit"],
                    sparse_paths=sa_spec.get("sparse_paths"),
                )
        else:
            if not args.meshoptimizer_dir or not args.samples_dir:
                print(
                    "error: pass --fetch or specify both --meshoptimizer-dir and --samples-dir",
                    file=sys.stderr,
                )
                return 2
            meshoptimizer_dir = args.meshoptimizer_dir.resolve()
            samples_dir = args.samples_dir.resolve()

        with tempfile.TemporaryDirectory(prefix="blood_meshopt_conf_") as td_s:
            work_dir = Path(td_s)
            oracle_bin = work_dir / "meshopt_oracle"
            compile_oracle(meshoptimizer_dir, oracle_bin)

            cmd = [
                sys.executable,
                str(VERIFY_SCRIPT),
                "--repo-root",
                str(repo_root),
                "--meshoptimizer-dir",
                str(meshoptimizer_dir),
                "--samples-dir",
                str(samples_dir),
                "--oracle-bin",
                str(oracle_bin),
                "--work-dir",
                str(work_dir / "verify"),
                "--pinned-commits",
                str(PINNED_PATH),
            ]
            if report_path:
                cmd.extend(["--report", str(report_path)])
            if summary_path:
                cmd.extend(["--summary", str(summary_path)])

            proc = subprocess.run(cmd)
            return proc.returncode
    except Exception as exc:
        reason = str(exc)
        print(f"error: {reason}", file=sys.stderr)
        write_fallback_failure(repo_root, report_path, summary_path, pinned, reason)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
