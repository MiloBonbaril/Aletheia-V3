"""Logique pure de la boucle de génération, sur CPU et avec un faux modèle.

L'équivalence avec `model.generate` demande le vrai modèle et un GPU : `python engine.py`.
"""

import os
import sys
from types import SimpleNamespace

import torch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import engine as engine_module
from engine import PREFILL_COLUMNS, _chunks, _common_columns, _fits_prefill, _frames

EOS = 99


def test_chunks_follow_the_schedule_and_keep_the_last_size():
    sizes = [len(chunk) for chunk in _chunks(range(20), (2, 3, 5))]

    assert sizes == [2, 3, 5, 5, 5]


def test_chunks_give_a_short_tail_and_no_empty_chunk():
    assert [len(c) for c in _chunks(range(4), (2, 3))] == [2, 2]
    assert [len(c) for c in _chunks(range(5), (2, 3))] == [2, 3]
    assert list(_chunks([], (2,))) == []


def test_chunks_do_not_pull_more_than_the_current_chunk():
    pulled = []

    def frames():
        for index in range(100):
            pulled.append(index)
            yield index

    next(_chunks(frames(), (2, 3)))

    assert pulled == [0, 1]


def test_fits_prefill_bounds():
    prefix = 320

    assert _fits_prefill(prefix + PREFILL_COLUMNS, prefix)
    assert not _fits_prefill(prefix + PREFILL_COLUMNS + 1, prefix)  # texte trop long
    assert not _fits_prefill(PREFILL_COLUMNS - 1, prefix)  # prompt plus court que le graphe


def test_common_columns_stops_at_the_first_difference():
    first = torch.zeros((1, 11, 6), dtype=torch.long)
    second = torch.zeros((1, 11, 8), dtype=torch.long)
    second[0, 3, 4] = 1

    assert _common_columns(first, second) == 4
    assert _common_columns(first, first) == 6


class FakeModel:
    """Rend les tokens sémantiques donnés, et note ce que la boucle lui passe."""

    def __init__(self, semantics):
        self.semantics = iter(semantics)
        self.config = SimpleNamespace(
            max_seq_len=64, eos_token_id=EOS, ras_window_size=3, num_codebooks=10
        )
        self.previous = []
        self.steps = []

    def parameters(self):
        return iter([torch.zeros(1)])

    def _setup_generation_caches(self, batch_size, max_length, dtype):
        pass

    def _as_processor_list(self, value):
        return []

    def _slow_step(self, input_ids, cache_position, position_ids, attention_mask):
        if input_ids.shape[-1] == 1:
            self.steps.append((int(cache_position), int(position_ids), attention_mask.shape[1]))
        return torch.zeros((1, 4)), torch.zeros((1, 1, 4))

    def _sample_semantic(self, history, logits, processors, top_k, top_p, temperature, previous,
                         do_sample, generator):
        self.previous.append(None if previous is None else previous[0].tolist())
        return torch.tensor([next(self.semantics)])

    def _generate_codebooks(self, hidden, semantic, processors, top_k, top_p, temperature,
                            do_sample, generator):
        return semantic[:, None].repeat(1, 10)


def run(model, width=5):
    prompt = torch.zeros((1, 11, width), dtype=torch.long)
    mask = torch.ones((1, width), dtype=torch.long)
    engine = SimpleNamespace(model=model, prefill=None, prefix_length=0)
    return list(_frames(engine, prompt, mask))


def test_frames_stop_at_eos_and_advance_one_position_per_frame():
    model = FakeModel([1, 2, 3, EOS])

    frames = run(model)

    assert [int(f[0, 0]) for f in frames] == [1, 2, 3]
    assert model.steps == [(5, 5, 6), (6, 6, 7), (7, 7, 8)]


def test_frames_keep_the_ras_window_of_generate():
    # Comme dans `generate()`, le premier token n'entre jamais dans la fenêtre.
    model = FakeModel([1, 2, 3, 4, 5, EOS])

    run(model)

    assert model.previous == [None, [0, 0, 0], [0, 0, 2], [0, 2, 3], [2, 3, 4], [3, 4, 5]]


def test_frames_respect_max_frames_and_max_seq_len(monkeypatch):
    assert len(run(FakeModel([1] * 100), width=60)) == 4  # 64 - 60

    monkeypatch.setattr(engine_module, "MAX_FRAMES", 2)

    assert len(run(FakeModel([1] * 100))) == 2
