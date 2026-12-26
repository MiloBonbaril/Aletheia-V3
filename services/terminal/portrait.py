"""The living portrait of the console: a light copy of the live model of Aletheia.

The model and its engine live in the sibling repository ../2D_Aletheia
(docs/adr/0007). The console draws her even when io_visage is stopped, thus it
needs the files without that server. This module copies them into
web/aletheia/, which is not in git, and reduces the images: the full ones take
approximately four times more VRAM, and the GPU belongs to the models.

    ../../venv/bin/python portrait.py          # build it when a source is newer
    ../../venv/bin/python portrait.py --force

The daemon calls `refresh` at its start. With no sibling repository, or with no
Pillow, the console shows a still picture instead (web/brand/aletheia.webp).
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent.parent.parent / "2D_Aletheia"
TARGET = HERE / "web" / "aletheia"

# Pixels for one unit of the model. The console shows the bust at one pixel for
# one unit approximately, and the eyes are what the reader looks at.
SCALE = 1.7
SCALE_FACE = 3.0
FACE = ("Eye_", "Mouth_", "Brow_", "Glasses_", "Nose")


def sources(source: Path = SOURCE) -> list[Path]:
    return [
        source / "live" / "model.json",
        source / "engine" / "expressions.json",
        *sorted((source / "engine" / "src").glob("*.js")),
        *sorted((source / "live" / "parts").glob("*.png")),
    ]


def is_stale(source: Path = SOURCE, target: Path = TARGET) -> bool:
    """True when a source is newer than the copy. False when there is no source."""
    if not (source / "live" / "model.json").is_file():
        return False
    stamp = target / "live" / "model.json"
    if not stamp.is_file():
        return True
    built = stamp.stat().st_mtime
    return any(path.stat().st_mtime > built for path in [*sources(source), Path(__file__)])


def build(source: Path = SOURCE, target: Path = TARGET) -> int:
    """Write the copy and give its size in bytes."""
    from PIL import Image  # a late import: the daemon starts without Pillow

    model = json.loads((source / "live" / "model.json").read_text(encoding="utf-8"))
    fresh = target.with_name(target.name + ".new")
    shutil.rmtree(fresh, ignore_errors=True)
    (fresh / "live" / "parts").mkdir(parents=True)
    (fresh / "engine").mkdir()
    shutil.copytree(source / "engine" / "src", fresh / "engine" / "src")
    shutil.copy2(source / "engine" / "expressions.json", fresh / "engine" / "expressions.json")

    done: set[str] = set()

    def visit(node):
        """Find each image of the rig, with the rectangle that it fills."""
        if isinstance(node, list):
            for item in node:
                visit(item)
            return
        if not isinstance(node, dict):
            return
        image = node.get("image")
        if isinstance(image, str) and image.endswith(".png"):
            node["image"] = image[:-4] + ".webp"
            if image not in done:
                done.add(image)
                reduce(image, node.get("rect"))
        for value in node.values():
            visit(value)

    def reduce(image: str, rect) -> None:
        name = Path(image).stem
        with Image.open(source / image) as picture:
            picture = picture.convert("RGBA")
            wanted = SCALE_FACE if name.startswith(FACE) else SCALE
            if rect:
                ratio = wanted * (rect[2] - rect[0]) / picture.width
            else:
                ratio = wanted / 3.0  # the pieces have 3 pixels for one unit
            if ratio < 1:
                size = (max(1, round(picture.width * ratio)), max(1, round(picture.height * ratio)))
                picture = picture.resize(size, Image.Resampling.LANCZOS)
            picture.save(fresh / (image[:-4] + ".webp"), quality=90, method=5)

    visit(model)
    (fresh / "live" / "model.json").write_text(
        json.dumps(model, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    shutil.rmtree(target, ignore_errors=True)
    fresh.rename(target)
    return sum(path.stat().st_size for path in target.rglob("*") if path.is_file())


def refresh() -> str:
    """Build the copy when it is necessary. Never raise: the portrait is a luxury."""
    try:
        if not is_stale():
            return "à jour" if (TARGET / "live" / "model.json").is_file() else "absent, image fixe"
        return f"reconstruit ({build() / 1e6:.1f} Mo)"
    except Exception as exc:
        return f"impossible à construire : {exc!r}"


if __name__ == "__main__":
    if "--force" in sys.argv:
        print(f"[terminal] portrait: {build() / 1e6:.1f} Mo")
    else:
        print(f"[terminal] portrait: {refresh()}")
