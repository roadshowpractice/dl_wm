#!/usr/bin/env python
"""Run a URL list with one downloader and one post-download worker."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import queue
import random
import re
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse


REPO_DIR = Path(__file__).resolve().parents[1]
ROUTER = REPO_DIR / "bin" / "call_router.py"
SENTINEL = object()


def timestamp():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def read_urls(path):
    """Read unique HTTP URLs in input order; ignore blank and comment text."""
    urls = []
    seen = set()
    with open(path, "r", encoding="utf-8") as source:
        for line in source:
            url = line.split("#", 1)[0].strip()
            if url.startswith(("http://", "https://")) and url not in seen:
                urls.append(url)
                seen.add(url)
    return urls


def video_log_name(url):
    parsed = urlparse(url)
    video_id = parse_qs(parsed.query).get("v", [None])[0]
    if not video_id:
        video_id = parsed.path.rstrip("/").split("/")[-1]
    safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", video_id or "video")
    return (safe_id or "video") + ".log"


def cpu_idle_percent():
    """Return the current idle percentage reported by one `top` sample."""
    result = subprocess.run(
        ["top", "-bn1"], capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        return None
    for line in result.stdout.splitlines():
        if line.startswith("%Cpu"):
            match = re.search(r"([0-9]+(?:\.[0-9]+)?)\s+id\b", line)
            if match:
                return float(match.group(1))
    return None


def wait_for_cpu(minimum, sleep_seconds, stop_event, emit, cpu_reader=cpu_idle_percent):
    """Wait in 30-second intervals until the requested idle CPU is available."""
    while not stop_event.is_set():
        available = cpu_reader()
        if available is None:
            emit("CPU check failed; stopping before the next download.")
            return False
        if available >= minimum:
            emit("CPU available: {:.1f}% idle (minimum {:.1f}%).".format(available, minimum))
            return True
        emit(
            "CPU available: {:.1f}% idle; need {:.1f}%. Sleeping {}s.".format(
                available, minimum, sleep_seconds
            )
        )
        if stop_event.wait(sleep_seconds):
            return False
    return False


def _terminate_processes(active_processes, active_lock, sig=signal.SIGTERM):
    with active_lock:
        processes = list(active_processes)
    for process in processes:
        try:
            os.killpg(process.pid, sig)
        except (ProcessLookupError, PermissionError):
            pass


def run_stage(url, stage, log_path, repo_dir, stop_event, active_processes, active_lock, task_file=None):
    """Run one router stage and stream its output to this video's log."""
    command = [sys.executable, str(ROUTER), url, "--{}-only".format(stage)]
    if task_file:
        command.extend(["--tasks", str(task_file)])
    Path(log_path).parent.mkdir(parents=True, exist_ok=True)
    with active_lock:
        if stop_event.is_set():
            return 130
        try:
            process = subprocess.Popen(
                command,
                cwd=repo_dir,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                start_new_session=True,
            )
        except OSError as exc:
            with open(log_path, "a", encoding="utf-8") as log:
                log.write("{} {} launch failed: {}\n".format(timestamp(), stage, exc))
            return 1
        active_processes.add(process)

    try:
        with open(log_path, "a", encoding="utf-8") as log:
            log.write("\n{} {} start: {}\n".format(timestamp(), stage, url))
            log.flush()
            if process.stdout:
                for line in process.stdout:
                    log.write(line)
                    log.flush()
            result = process.wait()
            log.write("{} {} exit: {}\n".format(timestamp(), stage, result))
            log.flush()
            return result
    finally:
        with active_lock:
            active_processes.discard(process)


def check_output_drive(repo_dir, progress_path):
    result = subprocess.run(
        [sys.executable, "-m", "lib.drive_check"],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    with open(progress_path, "a", encoding="utf-8") as log:
        if result.stdout:
            log.write(result.stdout)
        if result.stderr:
            log.write(result.stderr)
    return result.returncode == 0


def run_queue(
    urls,
    done_file,
    run_dir,
    gap_min=60,
    gap_max=180,
    min_cpu=30.0,
    cpu_sleep=30,
    repo_dir=REPO_DIR,
    stage_runner=None,
    cpu_gate=None,
    drive_check=None,
    emit=None,
    randint=random.randint,
    task_file=None,
):
    """Download and process in parallel, with a single worker for each stage."""
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    progress_path = run_dir / "_progress.log"
    done_path = Path(done_file)
    done_path.parent.mkdir(parents=True, exist_ok=True)
    done_path.touch(exist_ok=True)

    def progress(message):
        line = "{} {}".format(timestamp(), message)
        with open(progress_path, "a", encoding="utf-8") as log:
            log.write(line + "\n")
        print(line, flush=True)

    emit = emit or progress
    stop_event = threading.Event()
    active_processes = set()
    active_lock = threading.Lock()
    ready = queue.Queue(maxsize=1)
    results = {"processed": 0, "failed": 0, "skipped": 0, "aborted": False}
    results_lock = threading.Lock()

    with open(done_path, "r", encoding="utf-8") as done_stream:
        done_urls = {line.strip() for line in done_stream if line.strip()}
    pending = [url for url in urls if url not in done_urls]
    results["skipped"] = len(urls) - len(pending)
    progress(
        "queue: {} urls; {} already complete; one downloader, one processor; CPU gate {:.1f}%".format(
            len(urls), results["skipped"], min_cpu
        )
    )

    if not pending:
        progress("finished: no pending URLs")
        return 0

    if stage_runner is None:
        stage_runner = lambda url, stage, log_path, stop: run_stage(
            url, stage, log_path, repo_dir, stop, active_processes, active_lock, task_file
        )
    if cpu_gate is None:
        cpu_gate = lambda stop: wait_for_cpu(min_cpu, cpu_sleep, stop, progress)
    if drive_check is None:
        drive_check = lambda: check_output_drive(repo_dir, progress_path)

    def increment(key):
        with results_lock:
            results[key] += 1

    def process_worker():
        while True:
            url = ready.get()
            try:
                if url is SENTINEL:
                    return
                if stop_event.is_set():
                    progress("deferred processing for rerun: {}".format(url))
                    continue
                log_path = run_dir / video_log_name(url)
                progress("processing started: {}".format(url))
                try:
                    result = stage_runner(url, "process", str(log_path), stop_event)
                except Exception as exc:
                    progress("processing raised {}: {}".format(type(exc).__name__, exc))
                    result = 1
                if result == 0:
                    try:
                        with open(done_path, "a", encoding="utf-8") as done_stream:
                            done_stream.write(url + "\n")
                            done_stream.flush()
                            os.fsync(done_stream.fileno())
                    except OSError as exc:
                        progress("completion record failed for {}: {}".format(url, exc))
                        increment("failed")
                        continue
                    progress("complete: {}".format(url))
                    increment("processed")
                else:
                    progress("processing failed (exit {}): {}".format(result, url))
                    increment("failed")
            finally:
                ready.task_done()

    def download_worker():
        for index, url in enumerate(pending):
            if stop_event.is_set():
                break
            if index:
                delay = randint(gap_min, gap_max)
                progress("waiting {}s between downloads".format(delay))
                if stop_event.wait(delay):
                    break
            try:
                cpu_ready = cpu_gate(stop_event)
            except Exception as exc:
                progress("CPU check raised {}: {}".format(type(exc).__name__, exc))
                cpu_ready = False
            if not cpu_ready:
                if not stop_event.is_set():
                    progress("CPU gate could not be verified; stopping the queue.")
                    stop_event.set()
                    results["aborted"] = True
                break
            if stop_event.is_set():
                break
            try:
                output_ready = drive_check()
            except Exception as exc:
                progress("output drive check raised {}: {}".format(type(exc).__name__, exc))
                output_ready = False
            if not output_ready:
                progress("STOPPED: dl_wm output directory is not writable.")
                results["aborted"] = True
                stop_event.set()
                break

            log_path = run_dir / video_log_name(url)
            progress("download started: {}".format(url))
            try:
                result = stage_runner(url, "download", str(log_path), stop_event)
            except Exception as exc:
                progress("download raised {}: {}".format(type(exc).__name__, exc))
                result = 1
            if result == 0 and not stop_event.is_set():
                progress("download ready for processing: {}".format(url))
                ready.put(url)
            else:
                progress("download failed (exit {}): {}".format(result, url))
                increment("failed")
            if stop_event.is_set():
                break

    processor = threading.Thread(target=process_worker, name="pipeline-processor")
    downloader = threading.Thread(target=download_worker, name="pipeline-downloader")
    old_sigint = None

    def interrupt(_signum, _frame):
        stop_event.set()
        progress("interrupt received; stopping active stage processes")
        _terminate_processes(active_processes, active_lock, signal.SIGTERM)
        timer = threading.Timer(
            5.0,
            _terminate_processes,
            args=(active_processes, active_lock, signal.SIGKILL),
        )
        timer.daemon = True
        timer.start()

    if threading.current_thread() is threading.main_thread():
        old_sigint = signal.signal(signal.SIGINT, interrupt)

    processor.start()
    downloader.start()
    try:
        downloader.join()
    except KeyboardInterrupt:
        interrupt(signal.SIGINT, None)
        downloader.join()
    finally:
        ready.put(SENTINEL)
        processor.join()
        if old_sigint is not None:
            signal.signal(signal.SIGINT, old_sigint)

    progress(
        "finished: {} complete, {} failed, {} already done{}".format(
            results["processed"], results["failed"], results["skipped"],
            ", stopped for CPU/storage/interrupt" if results["aborted"] or stop_event.is_set() else "",
        )
    )
    if stop_event.is_set():
        return 130
    return 1 if results["failed"] or results["aborted"] else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", required=True, help="input file, one URL per line")
    parser.add_argument("--tasks", type=Path, help="router task preset")
    parser.add_argument("--done-file", help="completion file (default: <list>.done)")
    parser.add_argument("--log-dir", required=True, help="dated directory for progress and per-video logs")
    parser.add_argument("--gap-min", type=int, default=60)
    parser.add_argument("--gap-max", type=int, default=180)
    parser.add_argument("--min-cpu", type=float, default=30.0)
    parser.add_argument("--cpu-sleep", type=int, default=30)
    args = parser.parse_args(argv)

    if args.gap_min < 0 or args.gap_max < args.gap_min:
        parser.error("download gap must satisfy 0 <= gap-min <= gap-max")
    if not 0 <= args.min_cpu <= 100:
        parser.error("min-cpu must be between 0 and 100")
    if args.cpu_sleep <= 0:
        parser.error("cpu-sleep must be positive")

    urls = read_urls(args.list)
    if not urls:
        parser.error("queue contains no HTTP URLs")
    done_file = args.done_file or (args.list + ".done")
    if args.tasks:
        from call_router import load_task_preset, detect_vendor, canonicalize_vendor_url

        args.tasks = args.tasks.expanduser().resolve()
        try:
            preset = load_task_preset(args.tasks)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            parser.error(f"Invalid task preset: {exc}")
        effective = sorted(task for task, enabled in preset.items() if enabled)
        fingerprint = hashlib.sha256(json.dumps(effective).encode()).hexdigest()
        done_file += "." + fingerprint
        urls = list(dict.fromkeys(
            canonicalize_vendor_url(detect_vendor(url), url) if detect_vendor(url) else url
            for url in urls
        ))
    return run_queue(
        urls,
        done_file,
        args.log_dir,
        gap_min=args.gap_min,
        gap_max=args.gap_max,
        min_cpu=args.min_cpu,
        cpu_sleep=args.cpu_sleep,
        task_file=args.tasks,
    )


if __name__ == "__main__":
    sys.exit(main())
