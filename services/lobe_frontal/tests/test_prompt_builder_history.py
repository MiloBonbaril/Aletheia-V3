"""L'historique dans les messages envoyés au LLM : images expirées, résultats d'outils, rôles répétés."""

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.prompt_builder import PromptBuilder  # noqa: E402


@pytest.fixture
def builder(tmp_path):
    for name in ("PERSONA.md", "MEMORY.md", "USER.md"):
        (tmp_path / name).write_text(name, encoding="utf-8")
    return PromptBuilder(str(tmp_path))


def attachment(seconds):
    """Une pièce jointe Discord dont le lien expire dans `seconds` secondes."""
    return f"https://cdn.discordapp.com/attachments/1/2/image.png?ex={int(time.time() + seconds):x}"


def texts(content):
    return [content] if isinstance(content, str) else [item.get("text") for item in content]


@pytest.mark.parametrize("url, expired", [
    (attachment(3600), False),
    (attachment(-100), True),
    (attachment(60), True),  # marge de 5 minutes : le lien mourrait pendant l'inférence
    ("https://cdn.discordapp.com/attachments/1/2/image.png", False),
    ("https://cdn.discordapp.com/attachments/1/2/image.png?ex=zzz", False),
    ("https://example.com/image.png?ex=1", False),
    (None, False),
])
def test_expiry_of_a_discord_link(url, expired):
    assert PromptBuilder._is_discord_url_expired(url, time.time()) is expired


def test_an_expired_image_becomes_a_text(builder):
    def image(url):
        return {"type": "image_url", "image_url": {"url": url}}

    fresh = attachment(3600)
    messages = builder.build("et ça ?", images=[attachment(-1), fresh], history=[
        {"role": "user", "content": [image(attachment(-1)), image(fresh)]},
        {"role": "assistant", "content": "Vu."},
    ])
    assert messages[1]["content"] == [{"type": "text", "text": "[Image jointe expirée et inaccessible]"}, image(fresh)]
    assert messages[3]["content"][1:] == [{"type": "text", "text": "[Image jointe expirée]"}, image(fresh)]


def test_a_tool_result_joins_the_message_before_it(builder):
    messages = builder.build("merci", history=[
        {"role": "user", "content": "le chat ?"},
        {"role": "tool", "content": "Biscotte"},
        {"role": "assistant", "content": "Biscotte !"},
    ])
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "user"]
    assert messages[1]["content"] == "le chat ?\n\n[Information mémoire : Biscotte]"


def test_messages_in_a_row_from_the_user_become_one(builder):
    messages = builder.build("trois", history=[{"role": "user", "content": "un"}, {"role": "user", "content": "deux"}])
    assert [m["role"] for m in messages] == ["system", "user"]
    assert texts(messages[1]["content"])[:2] == ["un", "deux"]
    assert texts(messages[1]["content"])[2].endswith("] trois")


def test_the_history_never_starts_with_an_answer(builder):
    """La fenêtre de 20 messages coupe parfois juste avant une réponse d'Aletheia."""
    messages = builder.build("salut", history=[{"role": "assistant", "content": "réponse orpheline"}])
    assert [m["role"] for m in messages] == ["system", "user"]
