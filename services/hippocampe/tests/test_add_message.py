"""L'écriture d'un message, avec une fausse session : `add` est synchrone, `commit` ne l'est pas."""

import asyncio
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import database  # noqa: E402


class Session:
    def __init__(self, broken=False):
        self.broken, self.pending, self.saved, self.rolled_back = broken, [], [], False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def add(self, row):  # comme AsyncSession.add : ne s'attend pas (`await` ferait tout échouer)
        self.pending.append(row)

    async def commit(self):
        if self.broken:
            raise ConnectionError("base coupée")
        self.saved += [(row.role, row.content) for row in self.pending]

    async def rollback(self):
        self.rolled_back = True


def write(monkeypatch, session, role, content):
    monkeypatch.setattr(database, "AsyncSessionLocal", lambda: session)
    asyncio.run(database.add_message(role, content))


@pytest.mark.parametrize("content, stored", [
    ("salut", "salut"),
    ([{"type": "text", "text": "salut"}], json.dumps([{"type": "text", "text": "salut"}])),
])
def test_a_message_is_committed(monkeypatch, content, stored):
    session = Session()
    write(monkeypatch, session, "user", content)
    assert session.saved == [("user", stored)] and not session.rolled_back


def test_a_broken_database_rolls_back_and_does_not_raise(monkeypatch):
    session = Session(broken=True)
    write(monkeypatch, session, "user", "salut")
    assert session.saved == [] and session.rolled_back
