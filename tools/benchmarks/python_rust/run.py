"""Compare equal, generated launcher-like work; retain raw reproducible evidence.

The Rust worker is not a second launcher. Network, Java, browser, security
validation, caches and packaged application startup are outside this comparison.
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import queue
import random
import ssl
import statistics
import subprocess
import sys
import tempfile
import threading
import time


HERE = Path(__file__).resolve().parent
REPOSITORY = HERE.parents[2]
FIXTURE_SCHEMA = 1
TOOLCHAIN = "1.100.1"
OPERATIONS = ("inventory", "sha256", "catalog")


def statistics_ns(samples):
    ordered = sorted(samples)
    return {"samples": len(samples), "median_ms": statistics.median(samples) / 1e6,
            "p95_ms": ordered[math.ceil(len(samples) * .95) - 1] / 1e6,
            "min_ms": ordered[0] / 1e6, "max_ms": ordered[-1] / 1e6,
            "raw_ns": samples}


def captured(command, *, cwd=REPOSITORY, timeout=120):
    return subprocess.check_output(command, cwd=cwd, text=True, encoding="utf-8",
                                   errors="strict", timeout=timeout).strip()


def fixture(root):
    inventory = root / "inventory"
    hashing = root / "sha256"
    catalog = root / "catalog"
    for folder in (inventory, hashing, catalog):
        folder.mkdir()
    inventory_rows = []
    for index in range(4096):
        folder = inventory / f"group-{index // 64:03}"
        folder.mkdir(exist_ok=True)
        suffix = ".jar.disabled" if index % 9 == 0 else ".jar"
        payload = hashlib.sha256(f"inventory-{index}".encode()).digest() * (1 + index % 32)
        name = f"fixture-{index:05}{suffix}"
        (folder / name).write_bytes(payload)
        inventory_rows.append((f"group-{index // 64:03}/{name}", len(payload)))
    hash_rows = []
    for index in range(64):
        block = hashlib.sha256(f"hash-{index}".encode()).digest() * (1024 * 1024 // 32)
        (hashing / f"library-{index:03}.bin").write_bytes(block)
        hash_rows.append(f"library-{index:03}.bin\t{hashlib.sha256(block).hexdigest()}\n")
    rows = []
    for index in range(10_000):
        rows.append({
            "id": f"project-{index:05}", "title": f"Дополнение {index:05}",
            "project_type": "resourcepack" if index % 7 == 0 else "mod",
            "game_versions": ["1.20.1", "1.21.1"] if index % 3 else ["1.20.1"],
            "loaders": ["fabric", "neoforge"] if index % 4 else ["fabric"],
            "downloads": (index * 104729) % 1_000_000,
            "categories": ["utility", "worldgen"],
            "description": "Synthetic catalog metadata, generated locally; no network.",
            "files": [{"filename": f"project-{index:05}.jar", "size": 1024 + index,
                       "hashes": {"sha256": hashlib.sha256(str(index).encode()).hexdigest()}}],
        })
    data = json.dumps({"projects": rows}, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")
    (catalog / "catalog.json").write_bytes(data)
    selected = [{"id": row["id"], "title": row["title"], "downloads": row["downloads"],
                 "file": row["files"][0]["filename"]}
                for index, row in enumerate(rows) if index % 7 and index % 3 and index % 4]
    selected.sort(key=lambda row: (-row["downloads"], row["id"]))
    selected_bytes = json.dumps(selected, ensure_ascii=False, sort_keys=True,
                                separators=(",", ":")).encode("utf-8")
    inventory_manifest = "".join(f"{name}\t{size}\n" for name, size in sorted(inventory_rows)).encode()
    expected = {
        "inventory": {"files": len(inventory_rows), "bytes": sum(size for _, size in inventory_rows),
                      "disabled": len(range(0, 4096, 9)),
                      "sha256": hashlib.sha256(inventory_manifest).hexdigest()},
        "sha256": {"files": len(hash_rows), "bytes": 64 * 1024**2,
                   "sha256": hashlib.sha256("".join(hash_rows).encode()).hexdigest()},
        "catalog": {"matches": len(selected), "bytes": len(selected_bytes),
                    "sha256": hashlib.sha256(selected_bytes).hexdigest()},
    }
    return {"schema": FIXTURE_SCHEMA, "inventory_files": 4096,
            "inventory_directories": 64, "hash_files": 64, "hash_bytes": 64 * 1024**2,
            "catalog_projects": len(rows), "catalog_bytes": len(data),
            "catalog_sha256": hashlib.sha256(data).hexdigest(), "expected_results": expected}


class Worker:
    def __init__(self, command):
        started = time.perf_counter_ns()
        self.process = subprocess.Popen(command, cwd=HERE, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        text=True, encoding="utf-8", bufsize=1)
        self.lines = queue.Queue()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        try:
            ready = self.receive()
            self.startup_ns = time.perf_counter_ns() - started
            if ready.get("ready") is not True:
                raise RuntimeError("Benchmark worker did not become ready")
        except BaseException:
            self.close()
            raise

    def _read(self):
        try:
            for line in self.process.stdout:
                self.lines.put(line)
        finally:
            self.lines.put(None)

    def receive(self):
        try:
            line = self.lines.get(timeout=60)
        except queue.Empty:
            self.process.kill()
            raise RuntimeError("Benchmark worker response timed out") from None
        if line is None:
            self.process.wait(timeout=5)
            raise RuntimeError("Benchmark worker exited: " + self.process.stderr.read()[-2000:])
        return json.loads(line)

    def run(self, operation, root):
        self.process.stdin.write(json.dumps({"operation": operation, "root": str(root)}) + "\n")
        self.process.stdin.flush()
        answer = self.receive()
        if not isinstance(answer.get("elapsed_ns"), int) or answer["elapsed_ns"] <= 0:
            raise RuntimeError("Worker did not return a positive duration")
        return answer

    def close(self):
        if self.process.poll() is None:
            try:
                self.process.stdin.write('{"operation":"quit"}\n')
                self.process.stdin.flush()
                self.process.wait(timeout=5)
            except (BrokenPipeError, subprocess.TimeoutExpired):
                self.process.kill()
                self.process.wait(timeout=5)
        self.reader.join(timeout=2)
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            stream.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def cpu_description():
    if sys.platform.startswith("linux"):
        try:
            for line in Path("/proc/cpuinfo").read_text().splitlines():
                if line.startswith("model name"):
                    return line.partition(":")[2].strip()
        except OSError:
            pass
    return platform.processor()


def resource_limits():
    limits = {}
    if hasattr(os, "sched_getaffinity"):
        limits["cpu_affinity_count"] = len(os.sched_getaffinity(0))
    for filename in ("cpu.max", "memory.max"):
        try:
            limits[filename] = (Path("/sys/fs/cgroup") / filename).read_text().strip()
        except OSError:
            pass
    return limits


def source_identity():
    sources = [HERE / "run.py", HERE / "python_worker.py", HERE / "src/main.rs",
               HERE / "Cargo.toml", HERE / "Cargo.lock", HERE / "rust-toolchain.toml",
               REPOSITORY / "tools/measure_state_performance.py", REPOSITORY / "main.py",
               REPOSITORY / "requirements.txt"]
    try:
        commit = captured(["git", "rev-parse", "HEAD"])
        dirty = bool(captured(["git", "status", "--porcelain", "--untracked-files=no"]))
    except (OSError, subprocess.CalledProcessError):
        commit, dirty = None, None
    return {"commit": commit, "tracked_worktree_dirty": dirty,
            "source_sha256": {str(path.relative_to(REPOSITORY)).replace("\\", "/"):
                              hashlib.sha256(path.read_bytes()).hexdigest() for path in sources}}


def application_startup(samples):
    sys.path.insert(0, str(REPOSITORY))
    from launcher.store import Store
    rows = []
    for count in (1, 100):
        with tempfile.TemporaryDirectory(prefix="blockharbor-app-startup-") as folder:
            store = Store(Path(folder))
            for index in range(count):
                store.create(f"Synthetic build {index + 1}", "1.20.1", "vanilla")
            durations = []
            for _ in range(samples):
                with Worker([sys.executable, "-u", str(HERE / "python_worker.py"),
                             "--app-root", folder]) as worker:
                    durations.append(worker.startup_ns)
            rows.append({"profiles": count, **statistics_ns(durations)})
    return {"method": "Fresh process to serialized first real App.state(); synthetic profile preparation excluded",
            "data": "Same pre-created synthetic data directory per profile count; warm filesystem cache",
            "includes": ["process creation", "Python imports", "App construction", "first App.state", "JSON serialization", "ready-line IPC"],
            "excludes": ["HTTP server", "packaged EXE", "browser/window rendering", "Minecraft", "network"],
            "rust_equivalent": None, "results": rows}


def run(args):
    binary = args.rust_binary
    if binary is None:
        target = (REPOSITORY / "artifacts/python-rust-target").resolve()
        subprocess.run([args.cargo, "build", "--release", "--locked", "--target-dir", str(target)],
                       cwd=HERE, check=True, timeout=300)
        binary = target / "release" / ("blockharbor-language-benchmark.exe" if os.name == "nt"
                                        else "blockharbor-language-benchmark")
    binary = binary.resolve(strict=True)
    commands = {"python": [sys.executable, "-u", str(HERE / "python_worker.py")],
                "rust": [str(binary)]}
    result = {"schema": 1, "kind": "python-rust-launcher-workload-benchmark",
              "status": "PASS", "source": source_identity(),
              "environment": {"platform": platform.platform(), "machine": platform.machine(),
                              "cpu": cpu_description(), "logical_cpus": os.cpu_count(),
                              "container_limits": resource_limits(),
                              "python": platform.python_version(), "python_compiler": platform.python_compiler(),
                              "openssl": ssl.OPENSSL_VERSION,
                              "rustc": captured([args.rustc, "--version"], cwd=HERE),
                              "cargo": captured([args.cargo, "--version"], cwd=HERE),
                              "rust_profile": "release; opt-level=3; no target-cpu=native" if args.rust_binary is None
                                              else "Externally supplied binary; profile not verified by this runner",
                              "rust_binary_bytes": binary.stat().st_size,
                              "rust_binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest()},
              "method": {"samples": args.samples, "warmups": args.warmups,
                         "ordering": "Fixed-seed randomized Python/Rust order per paired sample",
                         "timing": "Worker monotonic wall time for equal work; IPC excluded",
                         "startup": "Fresh worker process to ready line; process creation, imports and IPC included",
                         "cache": "Warm OS page cache; generated fixture creation and correctness checks precede timing",
                         "percentiles": "Nearest-rank p95; report raw nanoseconds",
                         "network": "No network during timed workloads",
                         "validation": "Both full result digests match the generation oracle before timing and after every sample",
                         "limits": ["Not two implementations of the whole launcher",
                                    "No cold-disk or packaged UI startup measurement",
                                    "No Java/Minecraft, browser rendering, extraction or network download measurement",
                                    "No production safety-validation parity is claimed",
                                    "No production file-hash LRU hits in the SHA-256 workload",
                                    "Rust SHA-256 and Python hashlib use different optimized native implementations",
                                    "Shared CI/container load can affect measurements"]}}
    order = random.Random(278)
    with tempfile.TemporaryDirectory(prefix="blockharbor-language-bench-") as directory:
        root = Path(directory)
        result["fixture"] = fixture(root)
        result["workloads"] = {}
        with ExitStack() as stack:
            workers = {name: stack.enter_context(Worker(command)) for name, command in commands.items()}
            for operation in OPERATIONS:
                # Both implementations must agree before any statistical samples.
                checks = {name: worker.run(operation, root / operation) for name, worker in workers.items()}
                expected = result["fixture"]["expected_results"][operation]
                if any(check["result"] != expected for check in checks.values()):
                    raise RuntimeError(f"Result mismatch for {operation}: {checks}")
                for _ in range(args.warmups):
                    for worker in workers.values():
                        if worker.run(operation, root / operation)["result"] != expected:
                            raise RuntimeError("Warm-up result changed")
                durations = {"python": [], "rust": []}
                for _ in range(args.samples):
                    languages = list(workers)
                    order.shuffle(languages)
                    for name in languages:
                        answer = workers[name].run(operation, root / operation)
                        if answer["result"] != expected:
                            raise RuntimeError("Measured result changed")
                        durations[name].append(answer["elapsed_ns"])
                summary = {name: statistics_ns(samples) for name, samples in durations.items()}
                result["workloads"][operation] = {
                    "equivalence": "PASS", "result": expected,
                    "first_run_ms": {name: answer["elapsed_ns"] / 1e6 for name, answer in checks.items()},
                    **summary,
                    "python_over_rust_median": summary["python"]["median_ms"] / summary["rust"]["median_ms"],
                }
                print(f"{operation}: equal results, {args.samples} paired samples", flush=True)
        startups = {"python": [], "rust": []}
        for _ in range(args.samples):
            languages = list(commands)
            order.shuffle(languages)
            for name in languages:
                with Worker(commands[name]) as worker:
                    startups[name].append(worker.startup_ns)
        result["worker_startup"] = {name: statistics_ns(samples) for name, samples in startups.items()}
    if not args.skip_app_baseline:
        # This is the existing real Python App, not a fake Rust equivalent.
        baseline = captured([sys.executable, str(REPOSITORY / "tools/measure_state_performance.py"),
                             "--profiles", "1", "100", "--samples", "50"], timeout=180)
        result["python_application_baseline"] = json.loads(baseline)
        result["python_application_process_startup"] = application_startup(args.samples)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=21)
    parser.add_argument("--warmups", type=int, default=3)
    parser.add_argument("--rust-binary", type=Path)
    parser.add_argument("--cargo", default="cargo")
    parser.add_argument("--rustc", default="rustc")
    parser.add_argument("--skip-app-baseline", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not 5 <= args.samples <= 100 or not 1 <= args.warmups <= 10:
        parser.error("Use 5–100 samples and 1–10 warm-ups")
    report = run(args)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(args.output), "status": report["status"],
                      "ratios": {name: value["python_over_rust_median"]
                                 for name, value in report["workloads"].items()}}, ensure_ascii=False))


if __name__ == "__main__":
    main()
