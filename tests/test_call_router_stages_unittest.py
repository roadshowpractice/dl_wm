import importlib.util
import json
import pathlib
import sys
import tempfile
import types
import unittest
from unittest.mock import patch


STUB_NAMES = ("teton_utils", "tasks_lib", "vendor_router")

def load_call_router():
    previous = {name: sys.modules.get(name) for name in STUB_NAMES}
    teton_utils = types.ModuleType("teton_utils")
    teton_utils.load_config = lambda: {}
    teton_utils.load_app_config = lambda: {"metadata_dir": "./metadata"}
    teton_utils.resolve_repo_path = lambda path: path
    noop = lambda *_a, **_k: None
    teton_utils.initialize_logging = lambda: types.SimpleNamespace(info=noop, warning=noop, error=noop)
    tasks_lib = types.ModuleType("tasks_lib")
    tasks_lib.find_url_json = lambda *_a, **_k: (None, None)
    vendor_router = types.ModuleType("vendor_router")
    vendor_router.detect_vendor = lambda *_a, **_k: "youtube"
    vendor_router.canonicalize_vendor_url = lambda _vendor, url: url
    sys.modules.update({"teton_utils": teton_utils, "tasks_lib": tasks_lib, "vendor_router": vendor_router})
    module_path = pathlib.Path(__file__).resolve().parents[1] / "bin" / "call_router.py"
    spec = importlib.util.spec_from_file_location("call_router_stages", module_path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    try:
        spec.loader.exec_module(module)
    finally:
        for name, old in previous.items():
            if old is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old
    return module


call_router = load_call_router()


class RouterStageTests(unittest.TestCase):
    def test_download_stage_reuses_existing_metadata_and_media(self):
        with tempfile.TemporaryDirectory() as temp:
            media = pathlib.Path(temp) / "already-downloaded.mp4"
            media.write_bytes(b"media")
            metadata = {"default_tasks": {"perform_download": str(media)}}
            with patch.object(call_router, "find_url_json", return_value=("meta.json", metadata)), \
                    patch.object(call_router, "run_my_existing_downloader", side_effect=AssertionError("download should be reused")):
                result = call_router.download_stage("https://example.test/watch/1", temp, call_router.initialize_logging())
            self.assertEqual(result, ("meta.json", metadata, str(media)))

    def test_process_only_fails_when_media_is_missing_without_downloading(self):
        url = "https://www.youtube.com/watch?v=abcdefghijk"
        metadata = {"default_tasks": {"perform_download": "/missing/video.mp4"}}
        noop = lambda *_a, **_k: None
        with patch.object(call_router.os, "chdir"), \
                patch.object(call_router, "find_url_json", return_value=("meta.json", metadata)), \
                patch.object(call_router, "initialize_logging", return_value=types.SimpleNamespace(info=noop, warning=noop, error=noop)), \
                patch.object(call_router, "wait_for_download_file", return_value=False), \
                patch.object(call_router, "run_my_existing_downloader", side_effect=AssertionError("process-only must not download")), \
                patch.object(call_router.sys, "argv", ["call_router.py", url, "--process-only"]):
            self.assertEqual(call_router.main(), 1)

    def test_download_only_stops_after_metadata_and_media_check(self):
        url = "https://www.youtube.com/watch?v=abcdefghijk"
        noop = lambda *_a, **_k: None
        with tempfile.TemporaryDirectory() as temp:
            media = pathlib.Path(temp) / "ready.mp4"
            media.write_bytes(b"media")
            metadata = {"video_title": "ready", "default_tasks": {"perform_download": str(media)}}
            with patch.object(call_router.os, "chdir"), \
                    patch.object(call_router, "find_url_json", return_value=("meta.json", metadata)), \
                    patch.object(call_router, "initialize_logging", return_value=types.SimpleNamespace(info=noop, warning=noop, error=noop)), \
                    patch.object(call_router, "process_stage", side_effect=AssertionError("processing must be separate")), \
                    patch.object(call_router.sys, "argv", ["call_router.py", url, "--download-only"]):
                self.assertEqual(call_router.main(), 0)

    def test_cold_dry_run_does_not_download_or_repair_the_index(self):
        url = "https://www.youtube.com/watch?v=abcdefghijk"
        with patch.object(call_router.os, "chdir"), \
                patch.object(call_router, "find_url_json", return_value=(None, None)) as lookup, \
                patch.object(call_router, "run_my_existing_downloader", side_effect=AssertionError("dry run must not download")), \
                patch.object(call_router.sys, "argv", ["call_router.py", url, "--dry-run"]):
            self.assertEqual(call_router.main(), 0)
        self.assertFalse(lookup.call_args.kwargs["repair_index"])

    def test_presets_use_boolean_tasks_and_full_enchilada_defaults_to_reverse(self):
        conf = pathlib.Path(call_router.root_dir) / "conf"
        tasks = call_router.load_task_preset(conf / "full-enchilada.json")
        for kind in ("visual", "audio"):
            self.assertTrue(tasks[f"render_{kind}_reverse"])
            self.assertFalse(tasks.get(f"render_{kind}_commutator", False))
        with tempfile.TemporaryDirectory() as temp:
            invalid = pathlib.Path(temp) / "invalid.json"
            invalid.write_text(json.dumps({"default_tasks": {"perform_download": "yes"}}))
            with self.assertRaisesRegex(ValueError, "must be true or false"):
                call_router.load_task_preset(invalid)

    def test_enabled_task_without_script_fails(self):
        with self.assertLogs(level="WARNING"):
            self.assertEqual(call_router.execute_tasks({"unknown_enabled_task": True}, "url", "media.mp4"), 1)


if __name__ == "__main__":
    unittest.main()
