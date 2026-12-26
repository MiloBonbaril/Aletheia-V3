"""Checks for the light copy of the live model (portrait.py)."""

import json
import os
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import portrait  # noqa: E402

Image = pytest.importorskip("PIL.Image")


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "2D_Aletheia"
    (root / "live" / "parts").mkdir(parents=True)
    (root / "engine" / "src").mkdir(parents=True)
    Image.new("RGBA", (300, 150), (230, 167, 82, 255)).save(root / "live" / "parts" / "Hair.png")
    Image.new("RGBA", (60, 60), (30, 27, 36, 255)).save(root / "live" / "parts" / "Eye_L.png")
    (root / "live" / "model.json").write_text(json.dumps({
        "parts": [{"image": "live/parts/Hair.png"}, {"nested": {"image": "live/parts/Eye_L.png"}}],
    }))
    (root / "engine" / "expressions.json").write_text("{}")
    (root / "engine" / "src" / "avatar.js").write_text("export const x = 1;")
    return root


def test_build_reduces_the_images_and_rewrites_the_model(source, tmp_path):
    target = tmp_path / "web" / "aletheia"
    target.parent.mkdir()
    assert portrait.build(source, target) > 0
    model = json.loads((target / "live" / "model.json").read_text())
    assert model["parts"][0]["image"] == "live/parts/Hair.webp"
    assert model["parts"][1]["nested"]["image"] == "live/parts/Eye_L.webp"
    # The hair loses pixels, the eyes keep them: the reader looks at the eyes.
    with Image.open(target / "live" / "parts" / "Hair.webp") as hair:
        assert hair.width == round(300 * portrait.SCALE / 3)
    with Image.open(target / "live" / "parts" / "Eye_L.webp") as eye:
        assert eye.size == (60, 60)
    assert (target / "engine" / "src" / "avatar.js").is_file()
    assert not target.with_name("aletheia.new").exists()


def test_the_copy_is_stale_when_a_source_is_newer(source, tmp_path):
    target = tmp_path / "aletheia"
    assert portrait.is_stale(source, target)
    portrait.build(source, target)
    assert not portrait.is_stale(source, target)
    later = (target / "live" / "model.json").stat().st_mtime + 10
    os.utime(source / "engine" / "src" / "avatar.js", (later, later))
    assert portrait.is_stale(source, target)


def test_without_the_sibling_repository_there_is_nothing_to_build(tmp_path):
    assert not portrait.is_stale(tmp_path / "absent", tmp_path / "aletheia")


def test_refresh_never_raises(monkeypatch):
    def broken():
        raise OSError("disque plein")

    monkeypatch.setattr(portrait, "is_stale", broken)
    assert "disque plein" in portrait.refresh()


def test_every_service_of_the_manifest_has_an_organ():
    """The scene gives a silk to any name, but a known service deserves its own."""
    from supervisor import Manifest

    root = HERE.parent.parent.parent
    text = (HERE.parent / "web" / "organs.js").read_text(encoding="utf-8")
    table = text[text.index("const ORGANS"):text.index("const PATTERNS")]
    missing = [e.name for e in Manifest.load(HERE.parent / "services.toml", root).entries
               if f"  {e.name}: {{" not in table and f'"{e.name}": {{' not in table]
    assert not missing
