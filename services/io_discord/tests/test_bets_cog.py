"""Les paris, sans Discord : les commandes s'appellent par leur fonction, le fichier est temporaire."""

import asyncio
import json
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("DISCORD_TOKEN", "x")
os.environ.setdefault("DISCORD_USER_ID", "1")
os.environ.setdefault("TEXT_CHANNEL_ID", "1")
os.environ.setdefault("DISCORD_GUILD_ID", "42")

from cogs.bets import BetsCog  # noqa: E402

A, B = "<@11111>", "<@22222>"


@pytest.fixture
def cog(tmp_path):
    cog = BetsCog.__new__(BetsCog)  # sans __init__ : il ouvre le vrai data/bets.json
    cog.bot, cog.file_path, cog.bets = None, str(tmp_path / "bets.json"), {}
    return cog


def call(cog, command, *args, user=999):
    """Appelle une commande ; rend sa réponse : un texte, ou les champs de son embed."""
    answers = []

    async def send_message(text=None, embed=None):
        answers.append(text if embed is None else {f.name: f.value for f in embed.fields})

    interaction = SimpleNamespace(response=SimpleNamespace(send_message=send_message),
                                  user=SimpleNamespace(id=user, mention=f"<@{user}>"))
    asyncio.run(getattr(BetsCog, command).callback(cog, interaction, *args))
    assert len(answers) == 1
    return answers[0]


def on_disk(cog):
    with open(cog.file_path) as f:
        return json.load(f)


def open_bet(cog):
    return call(cog, "create_bet", "Finale", "2 buts d'écart", f"{A}  {B}")["Bet ID"]


def test_a_missing_file_gives_an_empty_book(cog):
    assert cog.load_bets() == {} and on_disk(cog) == {}


def test_a_new_bet_is_saved(cog):
    bet_id = open_bet(cog)
    assert on_disk(cog) == {bet_id: {"title": "Finale", "win_condition": "2 buts d'écart", "participants": [A, B],
                                     "bettors": {}, "resolved": False, "winner": None}}


def test_a_participant_must_be_a_mention(cog):
    assert "Invalid participant format: `Bob`" in call(cog, "create_bet", "Finale", "gagner", f"{A} Bob")
    assert cog.bets == {}


def test_a_bet_is_recorded_once_per_user(cog):
    bet_id = open_bet(cog)
    call(cog, "place_bet", bet_id, A, 100)
    call(cog, "place_bet", bet_id, B, 50)
    assert on_disk(cog)[bet_id]["bettors"] == {"999": {"participant": B, "amount": 50}}


@pytest.mark.parametrize("args, answer", [
    (("nope", A, 100), "does not exist"),
    ((None, "<@33333>", 100), "Invalid participant"),
    ((None, A, 0), "positive amount"),
    ((None, A, -50), "positive amount"),
])
def test_a_bad_bet_is_refused(cog, args, answer):
    bet_id = open_bet(cog)
    assert answer in call(cog, "place_bet", args[0] or bet_id, *args[1:])
    assert cog.bets[bet_id]["bettors"] == {}


def test_the_winners_share_the_whole_pool(cog):
    bet_id = open_bet(cog)
    for user, participant, amount in ((1, A, 100), (2, B, 200), (3, A, 300)):
        call(cog, "place_bet", bet_id, participant, amount, user=user)
    results = call(cog, "declare_winner", bet_id, A)["Results"]
    # 600 en jeu, 400 sur le gagnant : chacun reprend 1,5 fois sa mise.
    assert results.split("\n") == ["<@1> bet **100** and won **150.0**!", "<@3> bet **300** and won **450.0**!"]
    assert on_disk(cog)[bet_id]["winner"] == A


def test_a_resolved_bet_is_closed(cog):
    bet_id = open_bet(cog)
    assert call(cog, "declare_winner", bet_id, B)["Results"] == "No one placed a winning bet."
    assert "already resolved" in call(cog, "place_bet", bet_id, A, 100)
    assert "already resolved" in call(cog, "declare_winner", bet_id, A)
    assert cog.bets[bet_id]["winner"] == B
