#!/usr/bin/env python
# -*- coding: utf-8 -*-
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


def process_stage(url, found_file, found_data, media_path, logger, dry_run=False):
    """Run enabled post-download tasks using the existing metadata state."""
    if not os.path.isfile(media_path):
        logger.error("Input file does not exist: {}".format(media_path))
        return 1

    _print_metadata(found_file, found_data)
    failed_tasks = 0
    followups = carousel_followup_items(found_data, media_path)
    first_is_image = is_image_media(found_data, media_path)

    if first_is_image and found_data.get("default_tasks", {}).get("apply_watermark") is True:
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

    default_tasks = found_data.get("default_tasks", {})
    if not default_tasks:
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
        failed_tasks += execute_tasks(item_tasks, url, item_path, dry_run)

    return 1 if failed_tasks else 0


def main():
    try:
        os.chdir(root_dir)
        argv = sys.argv[1:]
        dry_run = "--dry-run" in argv
        download_only = "--download-only" in argv
        process_only = "--process-only" in argv
        if download_only and process_only:
            print("Choose only one of --download-only or --process-only.")
            return 2
        url_args = [arg for arg in argv if arg not in ("--dry-run", "--download-only", "--process-only")]
        if not url_args:
            print("Usage: python call_router.py <url> [--dry-run|--download-only|--process-only]")
            return 2

        raw_url = url_args[0].strip()
        vendor = detect_vendor(raw_url)
        url = canonicalize_vendor_url(vendor, raw_url) if vendor else raw_url
        load_config()
        logger = initialize_logging()
        if url != raw_url:
            logger.info("🔗 Normalized URL for metadata matching: {} -> {}".format(raw_url, url))
        app_config = load_app_config()
        metadata_dir = resolve_repo_path(app_config.get("metadata_dir", "./metadata"))
        os.makedirs(metadata_dir, exist_ok=True)
        logger.info("🔁 Task Router Started")

        if process_only:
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

        # Single-URL mode retains the original download -> processing behavior.
        return process_stage(url, found_file, found_data, media_path, logger, dry_run)

    except Exception as e:
        logging.error("Unexpected error in main(): {}".format(e))
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
