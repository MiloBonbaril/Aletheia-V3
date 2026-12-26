"""io_text sans NATS ni terminal : un faux bus, et des lignes à la place du clavier."""

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import main  # noqa: E402


class Bus:
    def __init__(self, fail=0):
        self.published, self.handlers, self.closed = [], {}, False
        self.fail = fail  # nombre de publications qui échouent d'abord

    async def subscribe(self, subject, cb):
        self.handlers[subject] = cb

    async def publish(self, subject, data):
        if self.fail:
            self.fail -= 1
            raise ConnectionError("bus coupé")
        self.published.append((subject, json.loads(data)))

    async def close(self):
        self.closed = True


def play(monkeypatch, *lines, bus=None):
    """Lance le service, tape les lignes, puis ferme l'entrée (Ctrl+D)."""
    bus = bus or Bus()
    typed = iter(lines)

    async def connect(*args, **kwargs):
        return bus

    monkeypatch.setattr(main.nats, "connect", connect)
    monkeypatch.setattr(main.sys, "stdin", SimpleNamespace(readline=lambda: next(typed, "")))
    asyncio.run(main.main())
    return bus


def sent(*texts):
    return [("io.user.msg.text", {"text": text}) for text in texts]


@pytest.mark.parametrize("send", [":w\n", ":send\n", "  :w  \n"])
def test_a_message_of_several_lines_goes_out_as_one(monkeypatch, send):
    bus = play(monkeypatch, "Salut\n", "ça va ?\n", send)
    assert bus.published == sent("Milo: Salut\nça va ?")
    assert bus.closed


def test_each_send_starts_a_new_message(monkeypatch):
    assert play(monkeypatch, "un\n", ":w\n", "deux\n", ":w\n").published == sent("Milo: un", "Milo: deux")


@pytest.mark.parametrize("clear", [":c\n", ":clear\n"])
def test_clear_forgets_the_lines_typed_so_far(monkeypatch, clear):
    assert play(monkeypatch, "brouillon\n", clear, "propre\n", ":w\n").published == sent("Milo: propre")


def test_an_empty_message_does_not_go_out(monkeypatch):
    assert play(monkeypatch, ":w\n", "effacé\n", ":c\n", ":w\n").published == []


@pytest.mark.parametrize("leave", [":q\n", ":quit\n", ""])
def test_leaving_drops_the_unsent_message_and_closes_the_bus(monkeypatch, leave):
    bus = play(monkeypatch, "jamais envoyé\n", leave, ":w\n")
    assert bus.published == [] and bus.closed


def test_a_command_inside_a_sentence_is_text(monkeypatch):
    assert play(monkeypatch, "tape :q pour quitter\n", ":w\n").published == sent("Milo: tape :q pour quitter")


def test_a_failed_send_does_not_stop_the_service(monkeypatch, capsys):
    bus = play(monkeypatch, "un\n", ":w\n", "deux\n", ":w\n", bus=Bus(fail=1))
    assert bus.published == sent("Milo: deux")
    assert "Erreur d'envoi: bus coupé" in capsys.readouterr().out


def test_without_nats_the_service_stops_with_a_message(monkeypatch, capsys):
    async def refuse(*args, **kwargs):
        raise ConnectionRefusedError("4222")

    monkeypatch.setattr(main.nats, "connect", refuse)
    asyncio.run(main.main())
    assert "Erreur de connexion à NATS: 4222" in capsys.readouterr().out


@pytest.mark.parametrize("data, shown", [
    (b'{"sequence": 0, "text": "Coucou.", "is_last": false}', "\033[36mCoucou.\033[0m\n"),
    (b'{"sequence": 1, "text": "", "is_last": true}', "\n> "),
    (b'{"sequence": 2, "text": "", "sound": "skype", "is_last": false}', "\033[36m🎺 skype\033[0m\n"),
])
def test_an_answer_appears_as_it_arrives(monkeypatch, capsys, data, shown):
    handler = play(monkeypatch).handlers["lobe.fragment_stream"]
    capsys.readouterr()
    asyncio.run(handler(SimpleNamespace(data=data)))
    assert capsys.readouterr().out == shown


def test_a_broken_fragment_does_not_raise(monkeypatch, capsys):
    handler = play(monkeypatch).handlers["lobe.fragment_stream"]
    asyncio.run(handler(SimpleNamespace(data=b"{")))
    assert "Erreur lors de la lecture du fragment" in capsys.readouterr().out
