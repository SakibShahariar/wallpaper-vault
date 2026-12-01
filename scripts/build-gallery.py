#!/usr/bin/env python3
"""Generate (and verify) the Wallpaper Vault gallery from the images at the repo root.

What it does
------------
Reads the category assignment from ``gallery/categories.json`` (the single
source of truth for which wallpaper belongs to which category) and
regenerates everything derived from it:

* ``gallery/thumbs/<stem>.webp``  — WebP preview of each image, resized
  to fit within 960x540 with the aspect ratio preserved (no crop), so
  images that are not exactly 16:9 get a thumbnail a few pixels under
  960x540 in one dimension — matching the thumbnails already committed
* ``gallery/sheets/<sheet>.webp`` — one contact sheet per category
  (8 columns, 180x92 cells, 4px horizontal / 20px vertical gaps,
  4px outer margin, 20px bottom margin — the layout of the sheets
  already committed in the repo)
* ``gallery/index.html``          — the browsable gallery page, rendered
  from ``scripts/gallery-template.html``
* ``README.md``                    — the total count, the per-category
  counts, and the JPEG/PNG/WebP format counts

Usage
-----
    python3 scripts/build-gallery.py            # regenerate what's stale
    python3 scripts/build-gallery.py --check    # verify, change nothing
    python3 scripts/build-gallery.py --force    # regenerate everything

``--check`` exits 0 when the committed gallery matches what the script
would generate, and 1 listing every mismatch. It compares the generated
``index.html``/README text byte-for-byte, and thumbnails/sheets by
existence and dimensions (lossy WebP re-encodes are not expected to be
byte-identical, so bytes are deliberately not compared).

Adding a wallpaper: drop the file at the repo root, add its filename to
the right category in ``gallery/categories.json`` (files are listed
alphabetically inside each category), then run this script.

Requirements: Python 3.9+ and Pillow (``pip install Pillow`` or
``dnf install python3-pillow``).
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
from pathlib import Path

try:
    from PIL import Image
except ImportError:  # pragma: no cover - import-time guard
    sys.exit("Pillow is required: pip install Pillow  (or: dnf install python3-pillow)")

ROOT = Path(__file__).resolve().parent.parent
GALLERY = ROOT / "gallery"
THUMBS = GALLERY / "thumbs"
SHEETS = GALLERY / "sheets"
MANIFEST = GALLERY / "categories.json"
TEMPLATE = Path(__file__).resolve().parent / "gallery-template.html"
INDEX = GALLERY / "index.html"
README = ROOT / "README.md"

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
THUMB_W, THUMB_H = 960, 540
THUMB_QUALITY = 80
SHEET_COLS = 8
CELL_W, CELL_H = 180, 92
GAP_X, GAP_Y = 4, 20
MARGIN_X, MARGIN_TOP, MARGIN_BOTTOM = 4, 4, 20
SHEET_BG = (16, 16, 16)
SIZE_LIMIT = 5_000_000  # README policy: under ~5 MB where possible
MIN_W, MIN_H = 1920, 1080


# --------------------------------------------------------------------------
# Manifest / inventory
# --------------------------------------------------------------------------

def load_manifest() -> list[dict]:
    with MANIFEST.open(encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise SystemExit(f"{MANIFEST} must be a JSON list of categories")
    return data


def root_images() -> list[Path]:
    return sorted(
        p for p in ROOT.iterdir()
        if p.is_file() and p.suffix.lower() in IMAGE_EXTS
    )


def validate(manifest: list[dict], images: list[Path]) -> list[str]:
    """Check the manifest against the images on disk. Returns problems."""
    problems: list[str] = []
    listed: dict[str, list[str]] = {}
    for cat in manifest:
        for name in cat.get("files", []):
            listed.setdefault(name, []).append(cat["slug"])
    on_disk = {p.name for p in images}
    for name, slugs in sorted(listed.items()):
        if len(slugs) > 1:
            problems.append(f"{name} is listed in more than one category: {slugs}")
        if name not in on_disk:
            problems.append(f"{name} is listed in '{slugs[0]}' but is not at the repo root")
    for name in sorted(on_disk - set(listed)):
        problems.append(f"{name} is at the repo root but in no category — add it to {MANIFEST.name}")
    for cat in manifest:
        files = cat.get("files", [])
        if files != sorted(files):
            problems.append(f"category '{cat['slug']}' is not listed alphabetically")
    return problems


def policy_warnings(images: list[Path]) -> list[str]:
    warnings: list[str] = []
    for path in images:
        try:
            with Image.open(path) as im:
                w, h = im.size
        except Exception as exc:  # unreadable image: warn, don't crash the run
            warnings.append(f"{path.name}: cannot be opened ({exc})")
            continue
        if w < MIN_W or h < MIN_H:
            warnings.append(f"{path.name}: {w}x{h} is below the {MIN_W}x{MIN_H} policy")
        if path.stat().st_size > SIZE_LIMIT:
            warnings.append(
                f"{path.name}: {path.stat().st_size / 1e6:.2f} MB is over the ~5 MB policy"
            )
    return warnings


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------

def cover_crop(im: Image.Image, target_w: int, target_h: int) -> Image.Image:
    """Centre-crop *im* to the target aspect ratio, then resize to it."""
    src_w, src_h = im.size
    target_ratio = target_w / target_h
    if src_w / src_h > target_ratio:  # too wide: trim the sides
        new_w = int(src_h * target_ratio)
        left = (src_w - new_w) // 2
        im = im.crop((left, 0, left + new_w, src_h))
    else:  # too tall: trim top and bottom
        new_h = int(src_w / target_ratio)
        top = (src_h - new_h) // 2
        im = im.crop((0, top, src_w, top + new_h))
    return im.resize((target_w, target_h), Image.LANCZOS)


def fit_within(im: Image.Image, max_w: int, max_h: int) -> Image.Image:
    """Resize *im* to fit within max_w x max_h, preserving aspect ratio."""
    im = im.copy()
    im.thumbnail((max_w, max_h), Image.LANCZOS)
    return im


def expected_thumb_size(src: Path) -> tuple[int, int] | None:
    """The size the thumbnail of *src* should have: fit within 960x540."""
    size = image_size(src)
    if size is None:
        return None
    src_w, src_h = size
    scale = min(THUMB_W / src_w, THUMB_H / src_h, 1.0)
    return round(src_w * scale), round(src_h * scale)


def make_thumb(src: Path, dst: Path) -> None:
    with Image.open(src) as im:
        thumb = fit_within(im.convert("RGB"), THUMB_W, THUMB_H)
    thumb.save(dst, "WEBP", quality=THUMB_QUALITY)


def sheet_size(n: int) -> tuple[int, int]:
    rows = (n + SHEET_COLS - 1) // SHEET_COLS
    width = MARGIN_X * 2 + SHEET_COLS * CELL_W + (SHEET_COLS - 1) * GAP_X
    height = MARGIN_TOP + rows * CELL_H + (rows - 1) * GAP_Y + MARGIN_BOTTOM
    return width, height


def make_sheet(cat: dict, thumb_paths: list[Path], dst: Path) -> None:
    width, height = sheet_size(len(thumb_paths))
    sheet = Image.new("RGB", (width, height), SHEET_BG)
    for i, thumb_path in enumerate(thumb_paths):
        row, col = divmod(i, SHEET_COLS)
        with Image.open(thumb_path) as thumb:
            cell = cover_crop(thumb.convert("RGB"), CELL_W, CELL_H)
        x = MARGIN_X + col * (CELL_W + GAP_X)
        y = MARGIN_TOP + row * (CELL_H + GAP_Y)
        sheet.paste(cell, (x, y))
    sheet.save(dst, "WEBP", quality=THUMB_QUALITY)


def render_index(manifest: list[dict]) -> str:
    template = TEMPLATE.read_text(encoding="utf-8")
    total = sum(len(cat["files"]) for cat in manifest)
    sections: list[str] = []
    for cat in manifest:
        name = html.escape(cat["name"])
        cards: list[str] = []
        for filename in cat["files"]:
            stem = Path(filename).stem
            cards.append(
                f'      <button class="card" data-full="../{filename}" '
                f'data-name="{filename}" type="button" aria-label="Open {stem}">\n'
                f'        <img src="thumbs/{stem}.webp" alt="{stem}" '
                f'loading="lazy" decoding="async" width="960" height="540">\n'
                f'        <span class="label">{stem}</span>\n'
                f'      </button>'
            )
        sections.append(
            f'    <section id="cat-{cat["slug"]}">\n'
            f'      <h2>{name} <small>{len(cat["files"])}</small></h2>\n'
            f'      <div class="grid">\n'
            + "\n".join(cards)
            + '\n      </div>\n    </section>\n'
        )
    body = "".join(sections)
    return template.replace("{total}", str(total)).replace(
        "    <!-- SECTIONS -->\n", body
    )


def render_readme(manifest: list[dict], images: list[Path]) -> str:
    text = README.read_text(encoding="utf-8")
    total = len(images)
    text = re.sub(r"^\d+ desktop wallpapers,", f"{total} desktop wallpapers,",
                  text, count=1, flags=re.M)
    for cat in manifest:
        text = re.sub(
            rf"^(## {re.escape(cat['name'])} \()\d+(\))",
            rf"\g<1>{len(cat['files'])}\g<2>",
            text, count=1, flags=re.M,
        )
    counts = {"JPEG": 0, "PNG": 0, "WebP": 0}
    for path in images:
        counts[{".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WebP"}[
            path.suffix.lower()]] += 1
    text = re.sub(
        r"^\d+ JPEG, \d+ PNG, \d+ WebP\.",
        f"{counts['JPEG']} JPEG, {counts['PNG']} PNG, {counts['WebP']} WebP.",
        text, count=1, flags=re.M,
    )
    return text


# --------------------------------------------------------------------------
# Build / check
# --------------------------------------------------------------------------

def image_size(path: Path) -> tuple[int, int] | None:
    try:
        with Image.open(path) as im:
            return im.size
    except Exception:
        return None


def build(*, force: bool) -> int:
    manifest = load_manifest()
    images = root_images()
    problems = validate(manifest, images)
    if problems:
        print("Manifest problems — fix these first:")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    for warning in policy_warnings(images):
        print(f"warning: {warning}")

    THUMBS.mkdir(parents=True, exist_ok=True)
    SHEETS.mkdir(parents=True, exist_ok=True)

    made_thumbs = 0
    for cat in manifest:
        for filename in cat["files"]:
            src = ROOT / filename
            dst = THUMBS / (Path(filename).stem + ".webp")
            if not force and dst.exists() \
                    and image_size(dst) == expected_thumb_size(src) \
                    and dst.stat().st_mtime >= src.stat().st_mtime:
                continue
            make_thumb(src, dst)
            made_thumbs += 1
    print(f"thumbnails: {made_thumbs} (re)generated")

    made_sheets = 0
    for cat in manifest:
        dst = SHEETS / f"{cat['sheet']}.webp"
        thumb_paths = [THUMBS / (Path(f).stem + ".webp") for f in cat["files"]]
        newest_thumb = max(p.stat().st_mtime for p in thumb_paths)
        if not force and dst.exists() and image_size(dst) == sheet_size(len(thumb_paths)) \
                and dst.stat().st_mtime >= newest_thumb:
            continue
        make_sheet(cat, thumb_paths, dst)
        made_sheets += 1
    print(f"contact sheets: {made_sheets} (re)generated")

    index_text = render_index(manifest)
    if not INDEX.exists() or INDEX.read_text(encoding="utf-8") != index_text:
        INDEX.write_text(index_text, encoding="utf-8")
        print("gallery/index.html: updated")
    else:
        print("gallery/index.html: already up to date")

    readme_text = render_readme(manifest, images)
    if README.read_text(encoding="utf-8") != readme_text:
        README.write_text(readme_text, encoding="utf-8")
        print("README.md: counts updated")
    else:
        print("README.md: counts already up to date")
    return 0


def check() -> int:
    manifest = load_manifest()
    images = root_images()
    problems = validate(manifest, images)
    for warning in policy_warnings(images):
        print(f"warning: {warning}")

    for cat in manifest:
        for filename in cat["files"]:
            thumb = THUMBS / (Path(filename).stem + ".webp")
            if not thumb.exists():
                problems.append(f"missing thumbnail: {thumb.relative_to(ROOT)}")
            elif image_size(thumb) != expected_thumb_size(ROOT / filename):
                expected = expected_thumb_size(ROOT / filename)
                actual = image_size(thumb)
                problems.append(
                    f"thumbnail has wrong dimensions: {thumb.relative_to(ROOT)} "
                    f"(expected {expected[0]}x{expected[1]}, "
                    f"found {actual[0]}x{actual[1]})"
                )
        sheet = SHEETS / f"{cat['sheet']}.webp"
        expected = sheet_size(len(cat["files"]))
        if not sheet.exists():
            problems.append(f"missing contact sheet: {sheet.relative_to(ROOT)}")
        elif image_size(sheet) != expected:
            problems.append(
                f"contact sheet has wrong dimensions: {sheet.relative_to(ROOT)} "
                f"(expected {expected[0]}x{expected[1]})"
            )

    if not INDEX.exists():
        problems.append("missing gallery/index.html")
    elif INDEX.read_text(encoding="utf-8") != render_index(manifest):
        problems.append("gallery/index.html is out of sync — run scripts/build-gallery.py")

    if README.read_text(encoding="utf-8") != render_readme(manifest, images):
        problems.append("README.md counts are out of sync — run scripts/build-gallery.py")

    if problems:
        print("Gallery is out of sync:")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print(f"OK: {len(images)} wallpapers, "
          f"{len(manifest)} categories, gallery in sync")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true",
                        help="verify the committed gallery without changing anything")
    parser.add_argument("--force", action="store_true",
                        help="regenerate all thumbnails and contact sheets")
    args = parser.parse_args(argv)
    if args.check and args.force:
        parser.error("--check and --force cannot be combined")
    return check() if args.check else build(force=args.force)


if __name__ == "__main__":
    raise SystemExit(main())
