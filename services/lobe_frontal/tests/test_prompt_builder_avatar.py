"""Chaque émotion que le prompt propose doit être reconnue par le moteur de l'avatar.

Le moteur vit dans le dépôt voisin ../2D_Aletheia : sa résolution des libellés
(engine/src/expressions.js, `resolve`) est recopiée ici, et le test lit ses alias.
"""
import json
import os
import sys
import unicodedata
import re

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.prompt_builder import AVATAR_EMOTIONS, PromptBuilder

EXPRESSIONS = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "..", "..", "..", "..", "2D_Aletheia", "engine", "expressions.json")


def normalize(label: str) -> str:
    s = unicodedata.normalize("NFD", label)
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def resolve(emotions: dict, label: str) -> str | None:
    s = normalize(label)
    if s in emotions:
        return s
    best, length = None, 0
    for emotion_id, e in emotions.items():
        for stem in [emotion_id, *e.get("aliases", [])]:
            if len(stem) > length and (" " + stem) in (" " + s):
                best, length = emotion_id, len(stem)
    return best


@pytest.mark.skipif(not os.path.exists(EXPRESSIONS), reason="dépôt ../2D_Aletheia absent")
def test_each_proposed_emotion_reaches_a_distinct_face():
    with open(EXPRESSIONS, encoding="utf-8") as f:
        emotions = json.load(f)["emotions"]
    resolved = [resolve(emotions, label) for label in AVATAR_EMOTIONS]
    assert None not in resolved, dict(zip(AVATAR_EMOTIONS, resolved))
    assert resolved == list(emotions), dict(zip(AVATAR_EMOTIONS, resolved))


def test_the_avatar_and_set_mood_list_the_same_emotions(tmp_path):
    builder = PromptBuilder(str(tmp_path))
    system = builder.build_system_prompt()
    assert "<avatar>" in system
    set_mood = next(t for t in builder.tools_schema if t["function"]["name"] == "set_mood")
    emotion_doc = set_mood["function"]["parameters"]["properties"]["emotion"]["description"]
    for label in AVATAR_EMOTIONS:
        assert label in system and label in emotion_doc
