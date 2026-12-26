"""Un pas d'inférence qui appelle un outil : lire ses chunks, écrire ses messages.

Le tour (main.py) et le brouillon (src/draft_turn.py) passent par ici. Le brouillon prépare le pas
suivant avant le tour : le tour ne le reprend que si les messages sont strictement les mêmes, donc
les deux doivent les écrire de la même façon.
"""

import json


def merge_tool_chunks(calls: dict[int, dict], tool_calls) -> None:
    """Ajoute à `calls` les morceaux d'appels d'outils d'un chunk (l'appel arrive en flux)."""
    for tc in tool_calls:
        call = calls.setdefault(tc.index, {
            "id": "", "type": "function", "function": {"name": "", "arguments": ""},
        })
        if getattr(tc, "id", None):
            call["id"] = tc.id
        call["function"]["name"] += getattr(tc.function, "name", None) or ""
        call["function"]["arguments"] += getattr(tc.function, "arguments", None) or ""


def assistant_message(content: str, thought: str, tool_calls: list[dict]) -> dict:
    """Le pas d'outil, tel qu'il revient dans les messages du tour. La réflexion en fait partie :
    les templates (Qwen3.5, LFM3, Gemma 4) la rendent après le dernier message utilisateur, comme à
    l'entraînement. Sans elle, le pas suivant relance un outil 5-6 % du temps (souvent un 2e
    get_from_memory) : LLM_RESEARCH, eval_gen.py suivi."""
    return {
        "role": "assistant",
        "content": content or None,
        **({"reasoning_content": thought} if thought else {}),
        "tool_calls": tool_calls,
    }


def tool_message(call_id: str, name: str, content: str) -> dict:
    return {"tool_call_id": call_id, "role": "tool", "name": name, "content": content}


def read_tool_step(chunks: list) -> dict | None:
    """Le message assistant d'un pas terminé, ou None si ce pas n'appelle pas d'outil."""
    content = thought = ""
    calls: dict[int, dict] = {}
    finish_reason = None
    for chunk in chunks:
        if not chunk.choices:
            continue
        delta = chunk.choices[0].delta
        thought += getattr(delta, "reasoning_content", None) or ""
        content += getattr(delta, "content", None) or ""
        merge_tool_chunks(calls, getattr(delta, "tool_calls", None) or [])
        finish_reason = chunk.choices[0].finish_reason or finish_reason
    if finish_reason != "tool_calls" or not calls:
        return None
    return assistant_message(content, thought, list(calls.values()))


async def foresee_results(message: dict, foresee) -> list[dict] | None:
    """Les résultats des outils d'un pas, connus d'avance et sans effet de bord, ou None si l'un
    d'eux ne peut pas l'être. `foresee` : coroutine (nom, arguments) → résultat ou None."""
    results = []
    for call in message["tool_calls"]:
        name = call["function"]["name"]
        content = await foresee(name, json.loads(call["function"]["arguments"] or "{}"))
        if content is None:
            return None
        results.append(tool_message(call["id"], name, content))
    return results
