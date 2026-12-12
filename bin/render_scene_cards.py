#!/usr/bin/env python3
"""Turn a scene_split.py output dir into review cards + forward/reverse JSONL.

Takes the segments.json + screenshots/clip_NN.jpg already produced by
bin/scene_split.py (screenshots are taken at each scene's midpoint) and:
  - renders one "card" per scene: that midpoint screenshot as the
    background, with the scene number burned on top (big, bold, a dark
    translucent bar behind it so it reads over any background)
  - writes scenes_forward.jsonl (chronological) and scenes_reverse.jsonl
    (reverse-chronological) — same records, just reordered, one JSON
    object per line, each with a card_path pointing at its rendered card

Usage:
    python3 bin/render_scene_cards.py <scene_clips_dir>
    (i.e. the --out-dir passed to, or defaulted by, scene_split.py —
    the directory containing segments.json, clips/, screenshots/)
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw, ImageFont, ImageOps

FONT_PATH = Path(__file__).resolve().parent.parent / "fonts" / "Inter-Bold.otf"


def render_card(screenshot_path: Path, scene_num: int, out_path: Path) -> None:
    im = Image.open(screenshot_path).convert("RGB")
    draw = ImageDraw.Draw(im, "RGBA")

    label = f"{scene_num:02d}"
    font_size = max(56, im.width // 6)
    font = ImageFont.truetype(str(FONT_PATH), font_size)

    bbox = draw.textbbox((0, 0), label, font=font)
    text_w = bbox[2] - bbox[0]
    x = (im.width - text_w) // 2
    y = int(im.height * 0.25)
    draw.text((x, y - bbox[1]), label, font=font, fill=(255, 20, 147, 255))

    im.save(out_path)


def render_canvas(scene_dir: Path, segments: list[dict]) -> Path:
    """Make labeled contact sheets with 24 scenes per page."""
    frames = []
    for index, segment in enumerate(segments, start=1):
        mid = (segment["start"] + segment["end"]) / 2
        raw = segment.get("raw") or []
        if raw:
            frame = min(raw, key=lambda item: abs((item["start"] + item["end"]) / 2 - mid))
            filename = frame["screenshot"]
            mid = (frame["start"] + frame["end"]) / 2
        else:
            filename = f'{segment["clip_id"]}.jpg'
        frames.append((index, mid, scene_dir / "screenshots" / filename))

    with Image.open(frames[0][2]) as sample:
        portrait = sample.height > sample.width
    if portrait:
        columns, cell_width, cell_height = 8, 144, 256
    else:
        columns, cell_width, cell_height = 6, 224, 126

    output_dir = scene_dir / "midpoint_gallery"
    output_dir.mkdir(exist_ok=True)
    title = "Audio turns" if scene_dir.name == "audio_scene_clips" else "Visual scenes"
    pages = []
    page_size = 24
    page_count = math.ceil(len(frames) / page_size)
    with TemporaryDirectory(prefix=".gallery-", dir=output_dir) as directory:
        staging = Path(directory)
        for start in range(0, len(frames), page_size):
            page_number = len(pages) + 1
            batch = frames[start:start + page_size]
            filename = f"page-{page_number:02d}.png"
            render_canvas_page(batch, (columns, cell_width, cell_height),
                               f"{title}  |  {page_number}/{page_count}", staging / filename)
            pages.append({"file": filename, "first_scene": batch[0][0], "last_scene": batch[-1][0]})
        output = output_dir / "index.json"
        index = staging / output.name
        index.write_text(json.dumps({"orientation": "portrait" if portrait else "landscape",
                                     "pages": pages}, indent=2) + "\n")
        for page in pages:
            (staging / page["file"]).replace(output_dir / page["file"])
        index.replace(output)
    expected = {page["file"] for page in pages}
    for old_page in output_dir.glob("page-*.png"):
        if old_page.name not in expected:
            old_page.unlink()
    return output


def render_canvas_page(frames, layout, title: str, output: Path) -> None:
    columns, cell_width, cell_height = layout
    columns = min(columns, len(frames))
    rows = math.ceil(len(frames) / columns)
    margin, gap, header, caption = 16, 8, 52, 27
    width = 2 * margin + columns * cell_width + (columns - 1) * gap
    height = header + margin + rows * (cell_height + caption) + (rows - 1) * gap
    canvas = Image.new("RGB", (width, height), (17, 17, 17))
    draw = ImageDraw.Draw(canvas)
    title_font = ImageFont.truetype(str(FONT_PATH), 20)
    label_font = ImageFont.truetype(str(FONT_PATH), 14)
    draw.text((margin, margin), title, fill="white", font=title_font)
    for offset, (number, mid, path) in enumerate(frames):
        row, column = divmod(offset, columns)
        x = margin + column * (cell_width + gap)
        y = header + row * (cell_height + caption + gap)
        with Image.open(path) as image:
            thumb = ImageOps.contain(image.convert("RGB"), (cell_width, cell_height), Image.Resampling.LANCZOS)
        canvas.paste(thumb, (x + (cell_width - thumb.width) // 2, y + (cell_height - thumb.height) // 2))
        minutes, tenths = divmod(round(mid * 10), 600)
        draw.text((x, y + cell_height + 5), f"{number:03d}   {minutes:02d}:{tenths / 10:04.1f}",
                  fill=(238, 238, 238), font=label_font)
    canvas.save(output)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("scene_dir", help="scene_split.py output dir (contains segments.json, clips/, screenshots/)")
    parser.add_argument("--canvas", action="store_true", help="Create labeled midpoint contact sheets")
    args = parser.parse_args(argv)

    scene_dir = Path(args.scene_dir).expanduser().resolve()
    segments_path = scene_dir / "segments.json"
    screenshots_dir = scene_dir / "screenshots"
    cards_dir = scene_dir / "cards"

    if not segments_path.exists():
        print(f"No segments.json in {scene_dir} — run bin/scene_split.py first", file=sys.stderr)
        return 1

    segments = json.loads(segments_path.read_text())
    if args.canvas:
        if not segments:
            print(f"No scenes in {segments_path}", file=sys.stderr)
            return 1
        print(f"canvas: {render_canvas(scene_dir, segments)} ({len(segments)} frames)")
        return 0
    cards_dir.mkdir(parents=True, exist_ok=True)

    records = []
    for i, seg in enumerate(segments, start=1):
        clip_id = seg["clip_id"]
        mid = (seg["start"] + seg["end"]) / 2
        screenshot = screenshots_dir / f"{clip_id}.jpg"
        card_path = cards_dir / f"{clip_id}_card.png"
        render_card(screenshot, i, card_path)
        records.append({
            "scene_num": i,
            "clip_id": clip_id,
            "start": seg["start"],
            "end": seg["end"],
            "midpoint": mid,
            "screenshot": str(screenshot),
            "card": str(card_path),
        })

    forward_path = scene_dir / "scenes_forward.jsonl"
    reverse_path = scene_dir / "scenes_reverse.jsonl"
    forward_path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records))
    reverse_path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in reversed(records)))

    print(f"cards: {cards_dir} ({len(records)} rendered)")
    print(f"forward: {forward_path}")
    print(f"reverse: {reverse_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
