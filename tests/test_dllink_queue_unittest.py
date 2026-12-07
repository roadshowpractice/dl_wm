import importlib.util
import os
import pathlib
import signal
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

MODULE_PATH = pathlib.Path(__file__).resolve().parents[1] / "bin" / "dllink_queue.py"
spec = importlib.util.spec_from_file_location("dllink_queue_unittest", MODULE_PATH)
dllink_queue = importlib.util.module_from_spec(spec)
assert spec and spec.loader
spec.loader.exec_module(dllink_queue)


class QueueTests(unittest.TestCase):
    def test_explicit_presets_use_independent_completion_records(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = pathlib.Path(temp)
            queue_path = folder / "urls.txt"
            queue_path.write_text("https://youtu.be/t_0J3UYn1b0\n")
            preset_path = folder / "tasks.json"
            router = types.SimpleNamespace(
                detect_vendor=lambda url: "youtube",
                canonicalize_vendor_url=lambda vendor, url: "https://www.youtube.com/watch?v=t_0J3UYn1b0",
                load_task_preset=lambda path: {"perform_download": True, "split_scenes": path.read_text() == "scenes"},
            )
            with patch.dict(sys.modules, {"call_router": router}), patch.object(dllink_queue, "run_queue") as run:
                options = ["--list", str(queue_path), "--log-dir", temp, "--tasks", str(preset_path)]
                preset_path.write_text("download")
                dllink_queue.main(options)
                first = run.call_args
                preset_path.write_text("scenes")
                dllink_queue.main(options)
                second = run.call_args
            self.assertEqual(first.args[0], ["https://www.youtube.com/watch?v=t_0J3UYn1b0"])
            self.assertNotEqual(first.args[1], second.args[1])
            self.assertEqual(second.kwargs["task_file"], preset_path)

    def test_read_urls_deduplicates_and_ignores_comments(self):
        with tempfile.TemporaryDirectory() as temp:
            path = pathlib.Path(temp) / "urls.txt"
            path.write_text(
                "# comment\nhttps://youtube.test/watch?v=one # note\n\n"
                "https://youtube.test/watch?v=one\nnot a url\n"
                "https://youtube.test/watch?v=two\n"
            )
            self.assertEqual(
                dllink_queue.read_urls(path),
                ["https://youtube.test/watch?v=one", "https://youtube.test/watch?v=two"],
            )

    def test_cpu_wait_sleeps_thirty_seconds_until_threshold(self):
        samples = iter([19.5, 29.9, 30.0])
        waits = []
        messages = []

        class Stop:
            def is_set(self):
                return False

            def wait(self, seconds):
                waits.append(seconds)
                return False

        self.assertTrue(
            dllink_queue.wait_for_cpu(30, 30, Stop(), messages.append, lambda: next(samples))
        )
        self.assertEqual(waits, [30, 30])
        self.assertIn("CPU available: 30.0%", messages[-1])

    def test_cpu_check_parses_top_idle_value(self):
        old_run = dllink_queue.subprocess.run
        dllink_queue.subprocess.run = lambda *_a, **_k: types.SimpleNamespace(
            returncode=0,
            stdout="%Cpu(s): 5.0 us, 2.0 sy, 0.0 ni, 81.0 id, 12.0 wa\n",
        )
        try:
            self.assertEqual(dllink_queue.cpu_idle_percent(), 81.0)
        finally:
            dllink_queue.subprocess.run = old_run

    def test_next_download_starts_while_first_item_is_processing(self):
        first = "https://youtube.test/watch?v=first"
        second = "https://youtube.test/watch?v=second"
        processing_started = threading.Event()
        finish_processing = threading.Event()
        second_download_started = threading.Event()
        result_holder = []

        def stage_runner(url, stage, _log, _stop):
            if stage == "download" and url == second:
                if processing_started.wait(2):
                    second_download_started.set()
                return 0
            if stage == "process" and url == first:
                processing_started.set()
                finish_processing.wait(3)
            return 0

        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            run = threading.Thread(
                target=lambda: result_holder.append(
                    dllink_queue.run_queue(
                        [first, second],
                        root / "urls.done",
                        root / "logs",
                        gap_min=0,
                        gap_max=0,
                        min_cpu=30,
                        stage_runner=stage_runner,
                        cpu_gate=lambda _stop: True,
                        drive_check=lambda: True,
                        emit=lambda _message: None,
                        randint=lambda _low, _high: 0,
                    )
                )
            )
            run.start()
            self.assertTrue(second_download_started.wait(3))
            self.assertFalse(finish_processing.is_set())
            finish_processing.set()
            run.join(3)
            self.assertFalse(run.is_alive())
            self.assertEqual(result_holder, [0])
            self.assertEqual((root / "urls.done").read_text().splitlines(), [first, second])

    def test_failed_processing_is_not_marked_done_and_completed_urls_are_skipped(self):
        urls = ["https://youtube.test/watch?v=one", "https://youtube.test/watch?v=two"]
        seen = []

        def stage_runner(url, stage, _log, _stop):
            seen.append((url, stage))
            return 1 if stage == "process" and url == urls[1] else 0

        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            done_file = root / "urls.done"
            done_file.write_text(urls[0] + "\n")
            result = dllink_queue.run_queue(
                urls,
                done_file,
                root / "logs",
                gap_min=0,
                gap_max=0,
                stage_runner=stage_runner,
                cpu_gate=lambda _stop: True,
                drive_check=lambda: True,
                emit=lambda _message: None,
                randint=lambda _low, _high: 0,
            )
            self.assertEqual(result, 1)
            self.assertNotIn(urls[0], [url for url, _stage in seen])
            self.assertIn((urls[1], "download"), seen)
            self.assertIn((urls[1], "process"), seen)
            self.assertEqual(done_file.read_text().splitlines(), [urls[0]])

    def test_interrupt_leaves_current_url_retryable(self):
        url = "https://youtube.test/watch?v=retry"
        interrupted = threading.Event()

        def interrupted_stage(_url, _stage, _log, stop):
            while not stop.wait(0.01):
                pass
            interrupted.set()
            return 130

        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            done_file = root / "urls.done"
            timer = threading.Timer(0.05, lambda: os.kill(os.getpid(), signal.SIGINT))
            timer.start()
            try:
                result = dllink_queue.run_queue(
                    [url], done_file, root / "logs", stage_runner=interrupted_stage,
                    cpu_gate=lambda _stop: True, drive_check=lambda: True,
                    emit=lambda _message: None,
                )
            finally:
                timer.join()
            self.assertEqual(result, 130)
            self.assertTrue(interrupted.is_set())
            self.assertEqual(done_file.read_text(), "")

            retried = []
            result = dllink_queue.run_queue(
                [url], done_file, root / "logs-retry",
                stage_runner=lambda _url, stage, _log, _stop: retried.append(stage) or 0,
                cpu_gate=lambda _stop: True, drive_check=lambda: True,
                emit=lambda _message: None,
            )
            self.assertEqual(result, 0)
            self.assertEqual(retried, ["download", "process"])
            self.assertEqual(done_file.read_text().splitlines(), [url])


if __name__ == "__main__":
    unittest.main()
