#!/usr/bin/env python
# -*- coding: utf-8 -*-
import argparse
import logging
from pathlib import Path
import sys
import os
import json
import logging
import traceback
import subprocess
import time

# Add lib path to sys.path
current_dir = os.path.dirname(os.path.abspath(__file__))
root_dir = os.path.dirname(current_dir)
lib_path = os.path.join(root_dir, "lib")
sys.path.append(lib_path)

# Import utilities
from teton_utils import initialize_logging, load_config, load_app_config, resolve_repo_path
from tasks_lib import find_url_json
from vendor_router import detect_vendor, canonicalize_vendor_url

# Map tasks to their respective scripts
TASK_DISPATCH = {
    "perform_download": "bin/call_download.py",
    "apply_watermark": "bin/call_watermark.py",
    "extract_audio": "bin/call_extract_audio.py",
    "generate_srt": "bin/call_captions.py",
    "burn_srt": "bin/call_burn_srt.py",
    # Convert screenshot timestamps after all other tasks
    "post_processed": "bin/convert_screenshots.py",
    "split_scenes": "bin/call_split_scenes.py",
    "render_reverse": "bin/call_render_reverse.py",
}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}


def is_image_media(found_data, downloaded_path):
    """Return True when metadata or download path indicates image media."""
    metadata_media_type = str(found_data.get("media_type", "")).strip().lower()
    if metadata_media_type == "image":
        return True

    extension = os.path.splitext(str(downloaded_path))[1].strip().lower()
    return extension in IMAGE_EXTENSIONS

def execute_tasks(task_config, url, to_process, dry_run=False):
    """Run appropriate script for each task based on its config.
    Returns how many tasks failed (0 = all fine), so main() can exit non-zero."""
    failed = 0
    for task, status in task_config.items():
        script = TASK_DISPATCH.get(task)

        if not script:
            logging.warning("No script defined for task: {}".format(task))
            if status is True:
                failed += 1
            continue

        # Use URL for download; use file path for all others
        task_input = url if task == "perform_download" else to_process

        if status is True:
            logging.info("🚀 Running task: {} -> {}".format(task, script))
            script_path = os.path.join(root_dir, script)
            if not os.path.isfile(script_path):
                logging.warning(
                    "Skipping task {}; script not found: {}".format(task, script_path)
                )
                failed += 1
                continue
            if dry_run:
                logging.info(
                    "[Dry Run] Would run: {} {} {}".format(
                        sys.executable, script_path, task_input
                    )
                )
            else:
                result = subprocess.run([sys.executable, script_path, task_input], cwd=root_dir)
                if result.returncode != 0:
                    failed += 1
                    logging.error(
                        "Task failed: {} (exit code: {})".format(
                            task, result.returncode
                        )
                    )
        elif isinstance(status, str):
            logging.info("✅ Task already completed: {} @ {}".format(task, status))
        else:
            logging.info("⏭️  Skipping task: {}".format(task))
    return failed


def carousel_followup_items(found_data, to_process):
    """Video items after the first in a carousel post. The downloader records
    only the first file as perform_download, so without this every later slide
    stopped at download."""
    items = found_data.get("items") or []
    if len(items) < 2:
        return []
    media_dir = os.path.dirname(to_process)
    first = os.path.basename(to_process)
    return [
        os.path.join(media_dir, item["filename"])
        for item in items
        if item.get("type") == "video" and item.get("filename") and item["filename"] != first
    ]


def item_task_state(found_data, item_path, write=True):
    """Per-item task state, kept in a <media>.json sidecar next to the file.
    The task scripts look for that sidecar before searching metadata/, so each
    item records its own outputs. Created on first run from the post's
    metadata with completed tasks reset to pending; reused (resumed) after."""
    sidecar = os.path.splitext(item_path)[0] + ".json"
    if os.path.isfile(sidecar):
        with open(sidecar, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data.get("default_tasks"), dict):
            return data["default_tasks"]

    data = {k: v for k, v in found_data.items() if k not in ("items", "manifest")}
    tasks = {
        task: (False if status is False else True)
        for task, status in (found_data.get("default_tasks") or {}).items()
    }
    tasks["perform_download"] = item_path
    data["default_tasks"] = tasks
    data["downloaded_file"] = item_path
    if write:
        with open(sidecar, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
    return tasks


def run_my_existing_downloader(url, logger):
    """Calls the known-good downloader script for the given URL."""
    logger.info("📥 Initiating download for: {}".format(url))

    script_path = os.path.join(root_dir, "bin/call_download.py")
    logger.info("📡 Streaming downloader output...")
    result = subprocess.run([sys.executable, script_path, url], cwd=root_dir)

    if result.returncode != 0:
        logger.error("Download script failed with exit code {}.".format(result.returncode))
        return False

    logger.info("✅ Downloader completed successfully.")
    return True


def wait_for_download_file(to_process, logger, timeout_seconds=90, poll_interval=3):
    """Wait briefly for downloader finalization when a temporary .part file exists."""
    if os.path.exists(to_process):
        return True

    directory = os.path.dirname(to_process) or "."
    base_name = os.path.splitext(os.path.basename(to_process))[0]
    candidates = [
        name
        for name in os.listdir(directory)
        if name.startswith(base_name) and name.endswith(".part")
    ] if os.path.isdir(directory) else []

    if not candidates:
        return False

    logger.info(
        "⏳ Found partial download(s) for {}; waiting up to {}s for final file...".format(
            base_name, timeout_seconds
        )
    )
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        if os.path.exists(to_process):
            logger.info("✅ Finalized download detected: {}".format(to_process))
            return True
        time.sleep(poll_interval)

    logger.warning(
        "⚠️ Download is still incomplete (.part file present). "
        "Wait for download to finish, then rerun call_router."
    )
    return False

def _print_metadata(found_file, found_data):
    print("Found in: {}".format(found_file))
    visible_fields = {
        "video_title": found_data.get("video_title"),
        "video_date": found_data.get("video_date"),
        "uploader": found_data.get("uploader"),
        "url": found_data.get("url"),
        "default_tasks": found_data.get("default_tasks", {}),
    }
    print(json.dumps(visible_fields, indent=2))


def _existing_media(found_data, logger, wait=True):
    task_state = (found_data or {}).get("default_tasks", {})
    media_path = task_state.get("perform_download") if isinstance(task_state, dict) else None
    if not isinstance(media_path, str) or not media_path:
        return None
    if os.path.isfile(media_path):
        return media_path
    if wait and wait_for_download_file(media_path, logger):
        return media_path
    return None


def download_stage(url, metadata_dir, logger):
    """Ensure both the metadata record and downloaded media are available."""
    found_file, found_data = find_url_json(url, metadata_dir=metadata_dir)
    media_path = _existing_media(found_data, logger, wait=True)

    # A completed metadata status can outlive media stored on a removed drive.
    # Treat that as a cache miss and let the existing downloader recover it.
    if not found_file or not media_path:
        logger.info("📥 No completed download and local media; running downloader...")
        if not run_my_existing_downloader(url, logger):
            logger.error("❌ Downloader failed before metadata and local media were available.")
            return None
        found_file, found_data = find_url_json(url, metadata_dir=metadata_dir)
        media_path = _existing_media(found_data, logger, wait=True)

    if not found_file or not found_data or not media_path:
        logger.error("❌ Download stage incomplete: metadata or local media is missing.")
        return None
    return found_file, found_data, media_path


def process_stage(url, found_file, found_data, media_path, logger, dry_run=False, preset=None):
    """Run enabled post-download tasks using the existing metadata state."""
    if not os.path.isfile(media_path):
        logger.error("Input file does not exist: {}".format(media_path))
        return 1

    def selected_tasks(state):
        if preset is None:
            return state
        return {
            task: state[task] if isinstance(state.get(task), str) else True
            for task in TASK_DISPATCH
            if task != "perform_download" and preset.get(task)
        }

    _print_metadata(found_file, found_data)
    default_tasks = selected_tasks(found_data.get("default_tasks", {}))
    failed_tasks = 0
    followups = carousel_followup_items(found_data, media_path)
    first_is_image = is_image_media(found_data, media_path)

    if first_is_image and default_tasks.get("apply_watermark") is True:
        # Photos get their own watermark step; the video one can't read stills.
        if dry_run:
            logger.info("[dry-run] would watermark photos: {}".format(found_file))
        else:
            logger.info("🚀 Watermarking photos -> bin/call_watermark_images.py")
            result = subprocess.run(
                [sys.executable, os.path.join(root_dir, "bin/call_watermark_images.py"), found_file], cwd=root_dir
            )
            if result.returncode != 0:
                logger.error("❌ Photo watermark failed (exit {})".format(result.returncode))
                failed_tasks += 1
    if first_is_image and not followups:
        if failed_tasks:
            return 1
        logger.info("Image media detected; download complete. Skipping video/audio pipeline.")
        return 0

    if not default_tasks and preset is None:
        logger.warning("No 'default_tasks' section found in metadata.")
        return 0

    if first_is_image:
        # Mixed carousel that opens on a photo: its video slides still run.
        logger.info("First carousel item is an image; processing its video items only.")
    else:
        logger.info("🛠 Tasks to evaluate: {}".format(list(default_tasks.keys())))
        failed_tasks += execute_tasks(default_tasks, url, media_path, dry_run)

    for item_path in followups:
        if not os.path.isfile(item_path):
            logger.error("Carousel item missing on disk: {}".format(item_path))
            failed_tasks += 1
            continue
        logger.info("🎞 Carousel item: {}".format(item_path))
        item_tasks = item_task_state(found_data, item_path, write=not dry_run)
        failed_tasks += execute_tasks(selected_tasks(item_tasks), url, item_path, dry_run)

    return 1 if failed_tasks else 0


SCENE_TASKS = {
    "split_scenes": ("visual", "split"),
    "split_audio_turns": ("audio", "audio-split"),
    "caption_visual_clips": ("visual", "srt"),
    "caption_audio_clips": ("audio", "srt"),
    "burn_visual_clip_captions": ("visual", "burn"),
    "burn_audio_clip_captions": ("audio", "burn"),
    "render_visual_reverse": ("visual", "reverse"),
    "render_audio_reverse": ("audio", "reverse"),
    "render_visual_commutator": ("visual", "commutator"),
    "render_audio_commutator": ("audio", "commutator"),
    "render_audio_canvas": ("audio", "canvas"),
    "render_visual_canvas": ("visual", "canvas"),
}


def load_task_preset(path):
    with open(path, encoding="utf-8") as stream:
        tasks = json.load(stream)["default_tasks"]
    if not isinstance(tasks, dict):
        raise ValueError("default_tasks must be an object")
    for task, enabled in tasks.items():
        if task not in TASK_DISPATCH and task not in SCENE_TASKS:
            raise ValueError(f"Unknown task: {task}")
        if type(enabled) is not bool:
            raise ValueError(f"{task} must be true or false")
    return tasks


def use_preset(tasks, metadata_path, data, media, logger, dry_run):
    if carousel_followup_items(data, media) or is_image_media(data, media):
        if any(tasks.get(task) for task in SCENE_TASKS):
            logger.error("Scene presets require a single video")
            return 1
        return process_stage(data["url"], metadata_path, data, media, logger, dry_run, preset=tasks)

    state = data.get("default_tasks", {})
    media = Path(media).absolute()
    lock_path = media.parent / ".router.lock"
    if dry_run:
        return run_preset(tasks, state, metadata_path, media, logger, True)

    import fcntl
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = json.loads(Path(metadata_path).read_text())["default_tasks"]
        return run_preset(tasks, state, metadata_path, media, logger, False)


def run_preset(tasks, state, metadata_path, media, logger, dry_run):
    from tasks_lib import update_task_output_path

    def current(outputs, inputs):
        return (bool(outputs) and all(path.is_file() for path in outputs)
                and all(path.is_file() for path in inputs)
                and min(path.stat().st_mtime_ns for path in outputs)
                >= max((path.stat().st_mtime_ns for path in inputs), default=0))

    for task, script in TASK_DISPATCH.items():
        if task == "perform_download" or not tasks.get(task):
            continue
        if task in ("split_scenes", "render_reverse"):
            continue
        saved = state.get(task)
        if isinstance(saved, str) and current([Path(saved)], [media]):
            logger.info("Reuse %s: %s", task, saved)
            continue
        logger.info("%s %s", "Would run" if dry_run else "Run", task)
        if not dry_run and subprocess.run([sys.executable, os.path.join(root_dir, script), str(media)], cwd=root_dir).returncode:
            return 1

    if not dry_run:
        state = json.loads(Path(metadata_path).read_text())["default_tasks"]

    def artifact(task, fallback):
        saved = state.get(task)
        return Path(saved).absolute() if isinstance(saved, str) and Path(saved).is_file() else fallback

    watermark = artifact("apply_watermark", media.with_name(f"{media.stem}_watermarked.mp4"))
    subtitles = artifact("generate_srt", media.with_suffix(".srt"))
    env = dict(os.environ, PIPELINE2_REPO=root_dir, PIPELINE2_PYTHON=sys.executable,
               PIPELINE2_WATERMARKED_VIDEO=str(watermark), PIPELINE2_SRT=str(subtitles),
               PIPELINE2_CAPTION_HISTOGRAM="0")
    invalidated = set()
    for task, (kind, mode) in SCENE_TASKS.items():
        if not tasks.get(task):
            continue
        folder = watermark.parent / ("scene_clips" if kind == "visual" else "audio_scene_clips")
        manifest = folder / "segments.json"
        rows = json.loads(manifest.read_text()) if manifest.is_file() else []
        names = [row["clip_id"] for row in rows]
        clips = [folder / "clips" / f"{name}.mp4" for name in names]
        srt_files = [folder / "subtitles" / f"{name}.srt" for name in names]
        burned = [folder / "clips_burned" / f"{name}.mp4" for name in names]
        render = folder / ("clips_labeled_reverse.mp4" if mode == "reverse" else "clips_labeled_reverse_forward_captioned.mp4")
        if mode in ("split", "audio-split"):
            outputs, inputs, receipt = ([manifest, *clips] if clips else []), [watermark], folder
        elif mode == "srt":
            outputs, inputs, receipt = srt_files, [manifest, subtitles], folder / "subtitles"
        elif mode == "burn":
            outputs, inputs, receipt = burned, [manifest, *clips, *srt_files], folder / "clips_burned"
        elif mode == "canvas":
            receipt = folder / "midpoint_gallery" / "index.json"
            pages = []
            if receipt.is_file():
                try:
                    pages = [receipt.parent / page["file"] for page in json.loads(receipt.read_text())["pages"]]
                except (ValueError, KeyError, TypeError):
                    pass
            screenshots = [
                folder / "screenshots" / raw["screenshot"]
                for row in rows for raw in (row.get("raw") or [{"screenshot": f'{row["clip_id"]}.jpg'}])
            ]
            outputs, inputs = ([receipt, *pages] if pages else []), [manifest, *screenshots]
        else:
            outputs, inputs, receipt = [render, render.with_suffix(".order.json")], [manifest, *burned], render
        if mode == "burn":
            fresh = bool(names) and all(
                current([output], [manifest, clip, srt])
                for output, clip, srt in zip(burned, clips, srt_files)
            )
        else:
            fresh = bool(names) and current(outputs, inputs)
        if fresh and (mode == "canvas" or kind not in invalidated):
            logger.info("Reuse %s: %s", task, receipt)
        else:
            logger.info("%s %s", "Would run" if dry_run else "Run", task)
            invalidated.add(kind)
            missing = [str(path) for path in inputs if not path.is_file()]
            if mode in ("burn", "reverse", "commutator", "canvas") and not names:
                missing.append(f"scene list in {manifest}")
            if missing:
                detail = ", ".join(missing[:3])
                if len(missing) > 3:
                    detail += f" and {len(missing) - 3} more"
                if dry_run:
                    logger.info("  Inputs still needed: %s", detail)
                else:
                    logger.error("Missing prerequisites for %s: %s", task, detail)
                    return 1
            if dry_run:
                continue
            args = ["bash", os.path.join(root_dir, "bin/wrappers/pipeline2"), media.stem, mode]
            if kind == "audio":
                args += ["--scene-set", "audio"]
            if subprocess.run(args, env=env, cwd=root_dir).returncode or not receipt.exists():
                return 1
        if not dry_run and state.get(task) != str(receipt):
            if not update_task_output_path(metadata_path, task, str(receipt))["updated_metadata"]:
                return 1
    if tasks.get("render_reverse"):
        if dry_run:
            logger.info("Would evaluate legacy render_reverse")
        else:
            return subprocess.run([sys.executable, os.path.join(root_dir, TASK_DISPATCH["render_reverse"]), str(media)], cwd=root_dir).returncode
    return 0


def main():
    parser = argparse.ArgumentParser(description="Download and process media")
    parser.add_argument("url")
    parser.add_argument("--tasks", type=Path, help="JSON task preset")
    parser.add_argument("--dry-run", action="store_true")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--download-only", action="store_true")
    modes.add_argument("--process-only", action="store_true")
    args = parser.parse_args()
    try:
        preset = load_task_preset(args.tasks.expanduser().resolve()) if args.tasks else None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(f"Invalid task preset: {exc}")
    try:
        os.chdir(root_dir)
        dry_run, download_only, process_only = args.dry_run, args.download_only, args.process_only

        raw_url = args.url.strip()
        vendor = detect_vendor(raw_url)
        url = canonicalize_vendor_url(vendor, raw_url) if vendor else raw_url
        load_config()
        if dry_run:
            logging.basicConfig(level=logging.INFO, format="%(message)s")
            logger = logging.getLogger(__name__)
        else:
            logger = initialize_logging()
        if url != raw_url:
            logger.info("🔗 Normalized URL for metadata matching: {} -> {}".format(raw_url, url))
        app_config = load_app_config()
        metadata_dir = resolve_repo_path(app_config.get("metadata_dir", "./metadata"))
        if not dry_run:
            os.makedirs(metadata_dir, exist_ok=True)
        logger.info("🔁 Task Router Started")

        if dry_run:
            found_file, found_data = find_url_json(url, metadata_dir=metadata_dir, repair_index=False)
            media_path = _existing_media(found_data, logger, wait=False)
            if not media_path:
                if process_only or (preset is not None and not preset.get("perform_download")):
                    logger.error("Missing registered local source for %s", url)
                    return 1
                logger.info("Would download %s", url)
                return 0
            if download_only:
                logger.info("Would reuse %s", media_path)
                return 0
            if preset is not None:
                return use_preset(preset, found_file, found_data, media_path, logger, True)
            return process_stage(url, found_file, found_data, media_path, logger, True)

        if process_only or (preset is not None and not preset.get("perform_download")):
            found_file, found_data = find_url_json(url, metadata_dir=metadata_dir)
            if not found_file or not found_data:
                logger.error("❌ Process stage cannot find metadata; run the download stage first.")
                return 1
            media_path = _existing_media(found_data, logger, wait=True)
            if not media_path:
                logger.error("❌ Process stage has no local media; returning failure for download recovery.")
                return 1
        else:
            result = download_stage(url, metadata_dir, logger)
            if not result:
                return 1
            found_file, found_data, media_path = result

        if download_only:
            _print_metadata(found_file, found_data)
            logger.info("✅ Download stage complete: metadata and local media are available.")
            return 0

        if preset is not None:
            return use_preset(preset, found_file, found_data, media_path, logger, False)

        # Single-URL mode retains the original download -> processing behavior.
        return process_stage(url, found_file, found_data, media_path, logger, dry_run)

    except Exception as e:
        logging.error("Unexpected error in main(): {}".format(e))
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
