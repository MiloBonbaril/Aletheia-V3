"""Le panneau de sortie de la TUI : les écritures se groupent, sans rien perdre ni mélanger."""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import tui  # noqa: E402


class Panel:
    def __init__(self):
        self.writes = []

    def write(self, text):
        self.writes.append(text)


def test_a_burst_of_tokens_gives_one_write(monkeypatch):
    monkeypatch.setattr(tui, "OUTPUT_FLUSH_SECONDS", 0.01)

    async def scenario():
        app = tui.LobeTUI()
        app.append_output("avant le mount")  # pas encore de panneau : ignoré, comme avant
        app.output_panel = panel = Panel()
        for token in ("Sa", "", "lut", " !"):
            app.append_output(token)
        assert panel.writes == []
        await asyncio.sleep(0.05)
        assert panel.writes == ["Salut !"]
        app.append_output("Suite")
        await asyncio.sleep(0.05)
        assert panel.writes == ["Salut !", "Suite"]

    asyncio.run(scenario())
