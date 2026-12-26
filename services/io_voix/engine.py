"""Moteur TTS Audio8 : chargement, quantization INT8, et génération par chunk.

Séparé de `main.py` pour que la logique modèle reste lisible sans le bruit NATS.

Le modèle est autorégressif (DualAR), au contraire de Kokoro qui rendait le fragment
entier en une passe. Le coût de synthèse est donc proportionnel à la durée parlée, et
attendre la fin d'un fragment ferait exploser le time-to-first-audio. `stream_fragment`
rend l'audio par tranches : la première est courte (elle fixe le TTFA), les suivantes
grandissent (elles amortissent le coût du décodage cumulatif).

La boucle de `generate()` est recopiée dans `_frames` : elle garde son état d'une tranche à
l'autre, donc le prompt n'est prefillé qu'une fois par fragment. La partie constante du
prompt (consigne et voix de référence) est prefillée une fois au démarrage ; chaque fragment
ne recalcule que les `PREFILL_COLUMNS` dernières colonnes, dans un graphe CUDA.

Trois optimisations sont nécessaires, pas décoratives. Sans elles le débit mesuré est
RTF 2,2 — plus lent que le temps réel, donc inutilisable :

1. `torch.compile(mode="reduce-overhead")` sur les deux boucles chaudes. Le modèle est
   limité par le lancement des kernels, pas par le calcul : un forward de 4 couches en
   896 de large coûtait 6,4 ms en eager. Les graphes CUDA font passer de 93,6 à
   18,5 ms/frame. Le benchmark officiel du modèle utilise lui aussi CUDA Graph.
2. Le masque d'attention rembourré à largeur fixe. `generate()` fait grandir le masque
   d'un token par frame ; sans rembourrage préalable Dynamo recompile à chaque frame et
   le démarrage ne finit jamais. `_causal_mask` rembourre de toute façon jusqu'à
   `max_seq_len`, donc le résultat est identique.
3. Les caches KV alloués une seule fois. `_setup_generation_caches` les réalloue à
   chaque appel de `generate()` ; les adresses bougent et les graphes CUDA capturés
   deviennent invalides à chaque chunk.

Le prefill et le premier décodage passent en plus par un graphe CUDA capturé à la main
(`_capture`) : en eager, 24 couches coûtent 20 ms quelle que soit la largeur, à cause du
seul lancement des kernels. Le graphe rejoue les mêmes kernels, en 9 ms.
"""

from __future__ import annotations

import itertools
import os
from typing import Callable, Iterable, Iterator, NamedTuple, Optional

import numpy as np

# Le cache de compilation d'Inductor va par défaut dans /tmp/torchinductor_$USER, et /tmp
# est un tmpfs sur la plupart des installations : il disparaît à chaque redémarrage, donc
# la compilation à froid (environ 110 s) revient à chaque fois. Sur un chemin persistant
# elle n'arrive qu'une fois par machine, et les démarrages suivants prennent 4 s.
# À définir avant l'import de torch. Occupe environ 430 Mo.
os.environ.setdefault(
    "TORCHINDUCTOR_CACHE_DIR",
    os.path.join(os.path.dirname(__file__), "models", ".inductor-cache"),
)
# Le décodage cumulatif alloue des tampons de plus en plus grands à chaque chunk. L'allocateur
# par défaut garde ces blocs et les découpe mal : mesuré à 4,6-5,3 Go après six fragments, pour
# 1,1 Go réellement alloué. Avec des segments extensibles le processus reste à 2,8 Go, sans
# écart de TTFA ni de RTF mesurable. À définir avant l'import de torch, comme le cache ci-dessus.
os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")

import torch
import torch.nn.functional as F
from torch.nn.attention import SDPBackend, sdpa_kernel
from transformers import AutoModel, AutoProcessor

MODEL_REPO = "Audio8/Audio8-TTS-Preview-0.6b"
# Révision épinglée : le modèle s'exécute avec `trust_remote_code=True`, donc le code
# téléchargé depuis le Hub tourne dans ce processus. On fige ce qui est exécuté.
MODEL_REVISION = "f07040f3d151f1ba0253bfb92cb2f5dd38b44594"
MODEL_DIR = os.getenv(
    "A8_MODEL_DIR", os.path.join(os.path.dirname(__file__), "models", "audio8-tts-0.6b")
)

QUANT = os.getenv("A8_QUANT", "int8").lower()
VOICE_WAV = os.getenv("A8_VOICE_WAV", "").strip()
VOICE_TEXT = os.getenv("A8_VOICE_TEXT", "").strip()
TEMPERATURE = float(os.getenv("A8_TEMPERATURE", "0.7"))
TOP_P = float(os.getenv("A8_TOP_P", "0.9"))
TOP_K = int(os.getenv("A8_TOP_K", "50"))
MAX_FRAMES = int(os.getenv("A8_MAX_FRAMES", "512"))
CHUNK_SCHEDULE = tuple(
    int(part) for part in os.getenv("A8_CHUNK_SCHEDULE", "3,4,5,8,16,32,64").split(",") if part.strip()
)
# Largeur fixe du prefill d'un fragment : le texte et ses balises (environ 7 colonnes) doivent y
# tenir, soit à peu près 300 caractères. Au-delà, prefill complet en eager (20 ms).
PREFILL_COLUMNS = 96
# `warmup` décode une fois chaque longueur jusqu'à celle-ci (voir `warmup`).
WARM_DECODE_FRAMES = 68


class Engine(NamedTuple):
    """Tout ce que `stream_fragment` doit connaître, monté une fois au démarrage."""

    model: object
    processor: object
    codec: object
    reference_codes: Optional[np.ndarray]
    reference_text: str
    sample_rate: int
    frame_samples: int
    # Graphes CUDA ; `None` sans GPU (et sans voix de référence pour le prefill).
    prefix_length: int = 0
    prefill: Optional[Callable] = None
    first_decode: Optional[Callable] = None


def ensure_model() -> str:
    """Télécharge le checkpoint s'il manque. Rend le dossier local."""
    if os.path.isfile(os.path.join(MODEL_DIR, "config.json")):
        return MODEL_DIR
    from huggingface_hub import snapshot_download

    print(f"📥 Téléchargement de {MODEL_REPO} (~1,3 Go)...")
    return snapshot_download(
        MODEL_REPO,
        revision=MODEL_REVISION,
        local_dir=MODEL_DIR,
        allow_patterns=["*.py", "*.json", "*.safetensors", "codec.pth", "tokenizer*"],
    )


def _pin_generation_caches(model) -> None:
    """Alloue les caches KV une seule fois (voir le point 3 de l'en-tête).

    Réutiliser le tampon est sûr : une position est toujours réécrite avant d'être lue, et
    `_causal_mask` masque tout ce qui dépasse le masque d'attention. Les positions de la
    partie constante du prompt restent valables d'un fragment à l'autre.
    """
    allocate = model._setup_generation_caches
    state: dict = {}

    def setup_once(batch_size, max_length, dtype):
        if state.get("key") == (batch_size, dtype):
            return
        allocate(batch_size, max_length, dtype)
        state["key"] = (batch_size, dtype)

    model._setup_generation_caches = setup_once


def _fast_step_positions(model):
    """Réécrit `_fast_step` avec `cache_position` en tenseur, et vérifie l'équivalence.

    L'original prend `position` en int Python et construit `torch.tensor([position])`
    dans le graphe. Dynamo spécialise donc sur la valeur : dix graphes pour les dix
    codebooks, plus un pour le Slow AR. C'est le poste dominant du démarrage — 178 s de
    compilation à froid, 31 s à chaud.

    En passant le tenseur déjà construit, il n'y a plus d'int à spécialiser : deux
    graphes au lieu de onze. La compilation tombe à 73 s à froid et 4 s à chaud, et le
    débit s'améliore aussi (RTF 0,32 -> 0,21) parce qu'un graphe générique se rejoue
    sans faire tourner le pool de graphes capturés.

    Le corps est recopié du modèle, donc l'assertion en fin de fonction est le garde-fou :
    elle compare la réécriture à l'originale et casse au démarrage si Audio8 change son
    `_fast_step`. La révision est épinglée, mais un `A8_MODEL_DIR` local peut diverger.
    """
    positions = [
        torch.tensor([index], device=model.device, dtype=torch.long)
        for index in range(model.config.num_codebooks)
    ]

    def fast_body(hidden, cache_position):
        rope = model.fast_freqs_cis[cache_position]
        key_mask = torch.ones(
            (hidden.shape[0], model.config.num_codebooks), device=hidden.device, dtype=torch.bool
        )
        mask = model._causal_mask(key_mask, cache_position, model.config.num_codebooks)
        for layer in model.fast_layers:
            hidden = layer(hidden, rope, mask, cache_position)
        return model.fast_output(model.fast_norm(hidden))[:, -1]

    probe = torch.randn(1, 1, model.config.dim, device=model.device, dtype=model.dtype)
    with torch.inference_mode():
        model._setup_generation_caches(1, model.config.max_seq_len, model.dtype)
        expected = model._fast_step(probe.clone(), 3).clone()
        model._setup_generation_caches(1, model.config.max_seq_len, model.dtype)
        actual = fast_body(probe.clone(), positions[3]).clone()
    delta = (expected.float() - actual.float()).abs().max().item()
    if delta != 0.0:
        raise SystemExit(
            f"La réécriture de _fast_step ne correspond plus au modèle (écart {delta}). "
            "Audio8 a changé cette fonction : reprenez `fast_body` sur la nouvelle version."
        )
    return fast_body, positions


def _compile_hot_loops(model) -> None:
    """Capture les deux boucles chaudes en graphes CUDA (points 1 et 2 de l'en-tête)."""
    key_length = model.config.max_seq_len

    fast_body, positions = _fast_step_positions(model)

    # Les sorties d'un graphe CUDA sont des tampons réécrits au replay suivant, et la
    # boucle de `generate()` garde `logits` en vie pendant les 10 pas du Fast AR. Sans
    # `.clone()`, PyTorch lève « accessing tensor output of CUDAGraphs that has been
    # overwritten ». Cloner coûte 311 Kio par frame, soit rien.
    compiled_fast = torch.compile(fast_body, mode="reduce-overhead", dynamic=False)
    model._fast_step = lambda hidden, position: compiled_fast(hidden, positions[position]).clone()

    eager_slow = model._slow_step
    compiled_slow = torch.compile(eager_slow, mode="reduce-overhead", dynamic=False)

    def slow_step(input_ids, cache_position, position_ids, attention_mask):
        # Le prefill a une largeur variable : il reste en eager. Seul le décodage
        # (1 token) est capturé, et c'est lui qui tourne des centaines de fois.
        if input_ids.shape[-1] != 1:
            return eager_slow(input_ids, cache_position, position_ids, attention_mask)
        mask = F.pad(attention_mask, (0, key_length - attention_mask.shape[1]))
        logits, hidden = compiled_slow(input_ids, cache_position, position_ids, mask)
        return logits.clone(), hidden.clone()

    model._slow_step = slow_step


def _capture(function: Callable, *examples: torch.Tensor) -> Callable:
    """Capture `function` en graphe CUDA, pour des entrées de forme fixe.

    Contrairement à `torch.compile`, le graphe rejoue les kernels de l'eager (prefill identique
    au bit ; décodage de 2 frames : écart mesuré de 0,004 au plus sur les échantillons),
    seul le coût de lancement en Python disparaît. (`torch.compile` à
    largeur variable ou grande sur ces poids INT8 mesure 100 à 300 ms par prefill.)

    Les tenseurs rendus sont les tampons du graphe : copiez-les avant le rejeu suivant.
    """
    buffers = [example.clone() for example in examples]
    graph = torch.cuda.CUDAGraph()
    with torch.inference_mode():
        function(*buffers)  # initialisations paresseuses (cuDNN, cuBLAS) hors de la capture
        with torch.cuda.graph(graph):
            outputs = function(*buffers)

    def replay(*inputs):
        for buffer, value in zip(buffers, inputs):
            buffer.copy_(value)
        graph.replay()
        return outputs

    return replay


def _common_columns(first: torch.Tensor, second: torch.Tensor) -> int:
    """Nombre de colonnes identiques en tête de deux prompts [1, 11, T]."""
    width = min(first.shape[-1], second.shape[-1])
    same = (first[:, :, :width] == second[:, :, :width]).all(dim=1)[0]
    return int(same.long().cumprod(0).sum())


def _fits_prefill(width: int, prefix_length: int) -> bool:
    """Vrai si les `PREFILL_COLUMNS` dernières colonnes couvrent tout ce qui n'est pas en cache."""
    return PREFILL_COLUMNS <= width and width - PREFILL_COLUMNS <= prefix_length


def _prepare_caches(model) -> None:
    model._setup_generation_caches(1, model.config.max_seq_len, next(model.parameters()).dtype)


def _capture_graphs(engine: Engine) -> Engine:
    """Met en cache la partie constante du prompt et capture les graphes du premier chunk."""
    model = engine.model
    first = CHUNK_SCHEDULE[0]
    codes = torch.zeros(
        (1, model.config.num_codebooks, first), dtype=torch.long, device=model.device
    )
    decode = _capture(engine.codec.decode, codes)
    engine = engine._replace(first_decode=decode)

    if engine.reference_codes is None:
        return engine
    # Deux textes qui diffèrent dès le premier token : leur début commun est la partie constante.
    (prompt, mask), (other, _) = _prompt(engine, "Oui."), _prompt(engine, "Non.")
    width = prompt.shape[-1]
    if width < PREFILL_COLUMNS:
        return engine
    _prepare_caches(model)
    positions = torch.arange(width, device=model.device)
    position_ids = mask.cumsum(-1).sub(1).clamp_min(0)
    with torch.inference_mode():
        model._slow_step(prompt, positions, position_ids, mask)  # remplit le cache du préfixe
    prefill = _capture(
        model._slow_step,
        prompt[:, :, -PREFILL_COLUMNS:],
        positions[-PREFILL_COLUMNS:],
        position_ids[:, -PREFILL_COLUMNS:],
        F.pad(mask, (0, model.config.max_seq_len - width)),
    )
    return engine._replace(prefill=prefill, prefix_length=_common_columns(prompt, other))


def _encode_reference(model, processor, wav_path: str, text: str) -> np.ndarray:
    """Encode le wav de référence en codes une fois pour toutes.

    Le clonage zero-shot remplace les voix préréglées de Kokoro : il n'y a plus de
    `ff_siwis`, la voix vient de cet extrait. Encoder à chaque fragment coûterait une
    passe de codec inutile, donc on garde les codes.
    """
    features = processor(
        text=["x"], reference_audio=[wav_path], reference_text=[text], return_tensors="pt"
    )
    with torch.inference_mode():
        codes, lengths = model.encode_audio(
            features["reference_audio_values"].to(model.device),
            features["reference_audio_lengths"].to(model.device),
        )
    return codes[0, :, : int(lengths[0])].cpu().numpy()


def build_engine() -> Engine:
    """Charge le modèle, le quantifie, capture les graphes, et prépare la voix."""
    path = ensure_model()
    processor = AutoProcessor.from_pretrained(path, trust_remote_code=True)
    model = AutoModel.from_pretrained(path, trust_remote_code=True, dtype=torch.bfloat16).eval()

    if torch.cuda.is_available():
        model = model.cuda()
        print(f"🟢 Audio8 sur GPU ({torch.cuda.get_device_name(0)}).")
    else:
        # ponytail: pas de repli CPU calibré. Le modèle est autorégressif ; sur CPU le
        # RTF dépasse largement 1 et le service ne tient aucune cible temps réel. Si le
        # CPU devient nécessaire, la voie prévue par Audio8 est le paquet ONNX INT4,
        # pas ce chemin torch.
        print("🔴 Aucun GPU CUDA — la synthèse sera bien plus lente que le temps réel.")

    if QUANT == "int8":
        from torchao.quantization import Int8WeightOnlyConfig, quantize_

        quantize_(model, Int8WeightOnlyConfig())
        torch.cuda.empty_cache() if torch.cuda.is_available() else None
        print("🔢 Poids en INT8 (torchao, weight-only).")
    else:
        print(f"🔢 Poids en bfloat16 (A8_QUANT={QUANT}).")

    # `_compile_hot_loops` d'abord : sa vérification d'équivalence réalloue les caches,
    # ce que `_pin_generation_caches` transforme ensuite en no-op.
    if torch.cuda.is_available():
        _compile_hot_loops(model)
    _pin_generation_caches(model)

    # Le codec en bfloat16, le type du modèle. Mesuré sur 200 frames : bf16 71 ms, fp32 122 ms.
    # Le fp16 est aussi rapide et dix fois plus précis au raccord (3,8e-3 contre 4,4e-2), mais
    # cuDNN y paie environ 300 ms à chaque nouvelle longueur décodée, et le décodage cumulatif
    # en produit sans cesse. Le bf16 paie environ 50 ms, le fp32 presque rien.
    codec = model.load_codec()

    reference_codes = None
    if VOICE_WAV:
        if not VOICE_TEXT:
            raise SystemExit("A8_VOICE_WAV est défini mais pas A8_VOICE_TEXT (transcription exacte).")
        reference_codes = _encode_reference(model, processor, VOICE_WAV, VOICE_TEXT)
        print(f"🎙️ Voix de référence : {VOICE_WAV} ({reference_codes.shape[1]} frames).")
    else:
        print(
            "⚠️ Aucune voix de référence (A8_VOICE_WAV / A8_VOICE_TEXT).\n"
            "   Audio8 tire alors une voix au hasard À CHAQUE FRAGMENT : la hauteur mesurée\n"
            "   varie de 108 à 215 Hz d'une phrase à l'autre, soit un locuteur différent à\n"
            "   chaque fois. Donnez une référence pour figer la voix (écart ramené à 2 %)."
        )

    # L'encodeur du codec ne sert qu'à la voix de référence, déjà encodée : 395 Mio rendus.
    # `decode` ne passe ni par `encoder`, ni par `pre_module`, ni par `downsample` : la
    # sortie est identique au bit près.
    codec.encoder = None
    codec.quantizer.pre_module = None
    codec.quantizer.downsample = None
    if torch.cuda.is_available():
        torch.cuda.empty_cache()

    engine = Engine(
        model=model,
        processor=processor,
        codec=codec,
        reference_codes=reference_codes,
        reference_text=VOICE_TEXT,
        sample_rate=model.config.codec_sample_rate,
        frame_samples=model.config.codec_frame_size,
    )
    return _capture_graphs(engine) if torch.cuda.is_available() else engine


def _decode(engine: Engine, codes: torch.Tensor) -> torch.Tensor:
    """Décode les codes en forme d'onde.

    On n'utilise pas `model.decode_audio` : elle re-caste le codec vers `model.dtype`
    (bfloat16) à chaque appel. Le type du codec se choisit une fois, dans `build_engine`.
    """
    with torch.inference_mode():
        if engine.first_decode is not None and codes.shape[-1] == CHUNK_SCHEDULE[0]:
            return engine.first_decode(codes)[0, 0].float()  # `.float()` copie le tampon
        return engine.codec.decode(codes)[0, 0].float()


def _prompt(engine: Engine, text: str):
    kwargs = {"text": [text], "return_tensors": "pt"}
    if engine.reference_codes is not None:
        kwargs["reference_codes"] = [engine.reference_codes]
        kwargs["reference_text"] = [engine.reference_text]
    features = engine.processor(**kwargs)
    features = {name: value.to(engine.model.device) for name, value in features.items()}
    with torch.inference_mode():
        return engine.model._prepare_prompt(**features)


def _prefill(engine: Engine, prompt: torch.Tensor, mask: torch.Tensor):
    """Remplit le cache KV pour ce prompt ; rend les logits et l'état de la dernière colonne."""
    model = engine.model
    width = prompt.shape[-1]
    positions = torch.arange(width, device=prompt.device)
    position_ids = mask.cumsum(-1).sub(1).clamp_min(0)
    if engine.prefill is None or not _fits_prefill(width, engine.prefix_length):
        return model._slow_step(prompt, positions, position_ids, mask)
    # On recalcule toujours `PREFILL_COLUMNS` colonnes, même si une partie est déjà en cache :
    # la forme reste fixe, et ces colonnes-là retrouvent la même valeur.
    logits, hidden = engine.prefill(
        prompt[:, :, -PREFILL_COLUMNS:],
        positions[-PREFILL_COLUMNS:],
        position_ids[:, -PREFILL_COLUMNS:],
        F.pad(mask, (0, model.config.max_seq_len - width)),
    )
    return logits.clone(), hidden.clone()


@torch.inference_mode()
def _frames(
    engine: Engine, prompt: torch.Tensor, mask: torch.Tensor, generator=None
) -> Iterator[torch.Tensor]:
    """La boucle de `ArkttsModel.generate`, recopiée, qui rend une frame [1, 10] à la fois.

    Mêmes tirages dans le même ordre : avec la même graine et le même prefill, les codes sont
    ceux de `generate()` en un seul appel (`python engine.py` le vérifie). L'état (cache KV,
    fenêtre RAS) survit entre deux tranches. L'étape suivante n'est calculée qu'à la demande,
    donc une tranche part au décodage sans attendre la frame d'après.
    """
    model = engine.model
    width = prompt.shape[-1]
    if width >= model.config.max_seq_len:
        raise ValueError(f"Prompt length {width} must be smaller than {model.config.max_seq_len}")
    _prepare_caches(model)
    logits, hidden = _prefill(engine, prompt, mask)
    length = mask.sum(-1)
    processors = model._as_processor_list(None)
    previous = None
    for step in range(min(MAX_FRAMES, model.config.max_seq_len - width)):
        semantic = model._sample_semantic(
            prompt[:, 0], logits, processors, TOP_K, TOP_P, TEMPERATURE, previous, True, generator
        )
        codebooks = model._generate_codebooks(
            hidden, semantic, processors, TOP_K, TOP_P, TEMPERATURE, True, generator
        )
        ended = int(semantic) == model.config.eos_token_id
        if previous is None:
            previous = torch.zeros(
                (1, model.config.ras_window_size), dtype=torch.long, device=prompt.device
            )
        else:
            previous = previous.roll(-1, dims=1)
            previous[:, -1] = semantic
        if ended:
            return
        yield codebooks

        column = torch.cat((semantic[:, None], codebooks), dim=1).unsqueeze(-1)
        mask = torch.cat((mask, mask.new_ones((1, 1))), dim=1)
        with sdpa_kernel(SDPBackend.MATH):
            logits, hidden = model._slow_step(
                column,
                torch.tensor([width + step], device=prompt.device),
                (length + step)[:, None],
                mask,
            )


def _chunks(frames: Iterable, schedule: tuple) -> Iterator[list]:
    """Groupe les frames selon la cadence ; la dernière taille sert pour toute la suite."""
    frames = iter(frames)
    for step in itertools.count():
        budget = schedule[min(step, len(schedule) - 1)]
        chunk = list(itertools.islice(frames, budget))
        if chunk:
            yield chunk
        if len(chunk) < budget:
            return


def stream_fragment(engine: Engine, text: str) -> Iterator[np.ndarray]:
    """Rend l'audio d'un fragment par tranches, dès que chaque tranche est prête.

    ponytail: le décodage est cumulatif — on redécode tout depuis la frame 0 et on
    n'émet que la queue nouvelle. Le codec est entièrement causal (`ArkttsCausalConv1d`,
    `ArkttsCausalConvTranspose1d`), donc le préfixe redécodé est identique au signal
    déjà joué et le raccord est propre sans fondu. Plafond : le décodeur tourne environ
    2 fois plus que nécessaire. Si le décodage devient le poste dominant, la sortie est
    de décoder une fenêtre glissante avec le champ réceptif du décodeur en contexte
    gauche, plutôt que tout l'historique.
    """
    prompt, mask = _prompt(engine, text)
    frames = []
    emitted = 0
    for chunk in _chunks(_frames(engine, prompt, mask), CHUNK_SCHEDULE):
        frames += chunk
        waveform = _decode(engine, torch.stack(frames, dim=2))
        if waveform.numel() > emitted:
            yield waveform[emitted:].cpu().numpy().astype(np.float32)
            emitted = waveform.numel()


def warmup(engine: Engine) -> None:
    """Force la compilation et la capture des graphes avant le premier vrai fragment.

    cuDNN paie aussi environ 20 ms à la première rencontre de chaque longueur décodée. Les
    longueurs des premières tranches (et des fragments courts) sont donc décodées ici.
    """
    for _ in stream_fragment(engine, "Bonjour."):
        pass
    codebooks = engine.model.config.num_codebooks
    for length in range(1, WARM_DECODE_FRAMES + 1):
        _decode(engine, torch.zeros((1, codebooks, length), dtype=torch.long, device=engine.model.device))


def _check_equivalence(engine: Engine, texts: list, frames: int = 96) -> None:
    """La boucle recopiée contre `model.generate`, puis le prefill en cache contre le complet."""
    model = engine.model
    full = engine._replace(prefill=None)
    semantic = slice(model.config.semantic_begin_id, model.config.semantic_end_id + 1)

    def seeded(seed: int):
        return torch.Generator(device=model.device).manual_seed(seed)

    def codes(source: Engine, prompt, mask, seed: int) -> torch.Tensor:
        return torch.stack(
            list(itertools.islice(_frames(source, prompt, mask, seeded(seed)), frames)), dim=2
        )

    worst = 0.0
    top1 = first = whole = same_frames = total_frames = 0
    cases = [(text, seed) for text in texts for seed in (1, 2, 3)]
    for text, seed in cases:
        prompt, mask = _prompt(engine, text)
        reference = model.generate(
            input_ids=prompt, attention_mask=mask, max_new_tokens=frames, do_sample=True,
            temperature=TEMPERATURE, top_p=TOP_P, top_k=TOP_K, generator=seeded(seed),
        )
        ours = codes(full, prompt, mask, seed)
        assert torch.equal(reference, ours), f"boucle différente de generate(): {text!r} graine {seed}"

        _prepare_caches(model)
        with torch.inference_mode():
            expected = _prefill(full, prompt, mask)[0].float()
            actual = _prefill(engine, prompt, mask)[0].float()
        worst = max(worst, (expected[:, semantic] - actual[:, semantic]).abs().max().item())
        top1 += int(expected.argmax() == actual.argmax())
        samples = [
            model._sample_semantic(
                prompt[:, 0], logits, model._as_processor_list(None), TOP_K, TOP_P, TEMPERATURE,
                None, True, seeded(seed),
            )
            for logits in (expected, actual)
        ]
        first += int(torch.equal(*samples))

        cached = codes(engine, prompt, mask, seed)
        length = min(cached.shape[-1], ours.shape[-1])
        differs = (cached[..., :length] != ours[..., :length]).any(dim=1)[0]
        same_frames += int((differs.long().cumsum(0) == 0).sum())
        total_frames += ours.shape[-1]
        whole += int(cached.shape == ours.shape and torch.equal(cached, ours))

    count = len(cases)
    print(f"✅ Boucle = generate() avec prefill complet : {count}/{count} identiques.")
    print(f"ℹ️ Prefill en cache contre complet : écart max des logits sémantiques {worst:.3f} ; "
          f"top-1 {top1}/{count} ; premier tirage {first}/{count} ; fragments identiques "
          f"{whole}/{count} ; frames identiques avant divergence {same_frames}/{total_frames}.")


if __name__ == "__main__":
    # Auto-vérification GPU : mêmes codes que `generate()`, cache du préfixe intact, signal
    # continu aux raccords, et chaque tranche prête avant la fin de la précédente.
    import time

    engine = build_engine()
    print("⏳ Compilation...")
    started = time.perf_counter()
    warmup(engine)
    print(f"   {time.perf_counter() - started:.1f}s")

    texts = [
        "Oui.",
        "Salut tout le monde !",
        "Aujourd'hui je vais vous montrer un tout nouveau tour de magie.",
        "Salut tout le monde, je teste ma nouvelle voix de synthese, et j'espere qu'elle vous plaira.",
    ]
    cache = [layer.attention.kv_cache for layer in engine.model.layers] if engine.prefill else []
    # Les colonnes que le prefill à largeur fixe ne réécrit jamais, même pour le texte le plus court.
    untouched = max(0, _prompt(engine, "A")[0].shape[-1] - PREFILL_COLUMNS)
    primed = [(c.keys[:, :, :untouched].clone(), c.values[:, :, :untouched].clone()) for c in cache]

    for text in texts:
        for chunk in stream_fragment(engine, text):
            pass
    for c, (keys, values) in zip(cache, primed):
        assert torch.equal(c.keys[:, :, :untouched], keys), "cache du préfixe modifié"
        assert torch.equal(c.values[:, :, :untouched], values), "cache du préfixe modifié"
    if cache:
        print(f"✅ Cache du préfixe intact sur {untouched} colonnes.")

    if torch.cuda.is_available():
        _check_equivalence(engine, texts)

    # Raccords : le signal streamé contre un décodage des mêmes codes en une seule fois.
    prompt, mask = _prompt(engine, texts[-1])
    frames = list(_frames(engine, prompt, mask))
    pieces, length = [], 0
    for chunk in _chunks(frames, CHUNK_SCHEDULE):
        length += len(chunk)
        waveform = _decode(engine, torch.stack(frames[:length], dim=2))
        pieces.append(waveform[sum(p.numel() for p in pieces):])
    gap = (torch.cat(pieces) - _decode(engine, torch.stack(frames, dim=2))).abs().max().item()
    print(f"✅ Raccords : écart max avec un décodage en une fois {gap:.4f}.")
    assert gap < 0.1, "discontinuité aux raccords"

    worst_margin, first_audio = float("inf"), []
    for text in texts * 5:
        started = time.perf_counter()
        marks = []
        for chunk in stream_fragment(engine, text):
            marks.append((time.perf_counter() - started, len(chunk) / engine.sample_rate))
        first_audio.append(marks[0][0])
        played = marks[0][0] + marks[0][1]
        for arrival, duration in marks[1:]:
            worst_margin = min(worst_margin, played - arrival)
            played = max(played, arrival) + duration
    print(f"TTFA médian {np.median(first_audio) * 1000:.0f} ms, max {max(first_audio) * 1000:.0f} ms ; "
          f"marge minimale {worst_margin * 1000:+.0f} ms sur {len(first_audio)} fragments.")
    assert worst_margin > 0, "sous-alimentation du buffer"
