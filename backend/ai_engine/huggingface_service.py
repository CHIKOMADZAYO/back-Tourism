import logging
import platform
import re
import threading
import time
from pathlib import Path
from typing import Any
import numpy as np
from django.conf import settings
from huggingface_hub import InferenceClient, snapshot_download

logger = logging.getLogger(__name__)

DEFAULT_CHAT_FALLBACK_MODELS = (
    "Qwen/Qwen2.5-7B-Instruct",
    "meta-llama/Llama-3.1-8B-Instruct",
)

# Process-level circuit breaker to avoid repeated 402/unsupported-model calls per request loop
_hf_cooldown_until: float = 0.0
_hf_last_status: str = "unconfigured"
_unsupported_models: set[str] = set()

# Lazily-loaded local ONNX embedder (same HF model, runs offline without API credits)
_local_embed_lock = threading.Lock()
_local_embedder: tuple[Any, Any, list[str]] | None = None
_local_embedder_model: str = ""
_local_embed_failed: bool = False


def get_hf_status() -> str:
    token = (getattr(settings, "HUGGINGFACE_API_TOKEN", "") or "").strip()
    if not token:
        return "unconfigured (using local_coastal_ml_fallback)"
    if time.monotonic() < _hf_cooldown_until:
        return _hf_last_status
    return "ready"


def _get_hf_client() -> InferenceClient | None:
    token = (getattr(settings, "HUGGINGFACE_API_TOKEN", "") or "").strip()
    if not token or time.monotonic() < _hf_cooldown_until:
        return None
    return InferenceClient(token=token, timeout=10.0)


def _hf_generate_text(
    client: InferenceClient,
    primary_model: str,
    prompt: str,
    max_tokens: int = 110,
    temperature: float = 0.3,
) -> tuple[str | None, str | None]:
    """
    Attempts Hugging Face chat_completion first; if the configured model is not a chat
    model, falls back to text_generation and supported chat models, and trips a short
    circuit breaker on 402 Payment Required so multi-hub forecasts fall back silently.
    """
    global _hf_cooldown_until, _hf_last_status

    candidates = [m for m in [primary_model, *DEFAULT_CHAT_FALLBACK_MODELS] if m]
    seen: set[str] = set()
    ordered_models = [
        m for m in candidates if not (m in seen or seen.add(m)) and m not in _unsupported_models
    ]

    for model_id in ordered_models:
        if time.monotonic() < _hf_cooldown_until:
            break
        try:
            resp = client.chat_completion(
                model=model_id,
                messages=[{"role": "user", "content": prompt}],
                max_tokens=max_tokens,
                temperature=temperature,
            )
            text = (resp.choices[0].message.content or "").strip()
            if text:
                _hf_last_status = f"active ({model_id})"
                return text, f"huggingface:{model_id}"
        except Exception as exc:
            err_msg = str(exc).lower()
            if "402" in err_msg or "payment required" in err_msg or "credit" in err_msg:
                _hf_cooldown_until = time.monotonic() + 600.0
                _hf_last_status = "quota_exhausted_402 (using local_coastal_ml_fallback)"
                logger.info("Hugging Face Inference credits exhausted; switching to local coastal ML fallback.")
                return None, None

            if "not a chat model" in err_msg or "model_not_supported" in err_msg:
                try:
                    gen_text = client.text_generation(
                        prompt,
                        model=model_id,
                        max_new_tokens=max_tokens,
                        temperature=temperature,
                    )
                    cleaned = (gen_text or "").strip()
                    if cleaned:
                        _hf_last_status = f"active ({model_id})"
                        return cleaned, f"huggingface:{model_id}"
                except Exception as text_exc:
                    t_msg = str(text_exc).lower()
                    if "402" in t_msg or "payment required" in t_msg:
                        _hf_cooldown_until = time.monotonic() + 600.0
                        _hf_last_status = "quota_exhausted_402 (using local_coastal_ml_fallback)"
                        logger.info("Hugging Face Inference credits exhausted; switching to local coastal ML fallback.")
                        return None, None
                    _unsupported_models.add(model_id)
                    logger.info("Model %s unavailable for text_generation; trying next fallback.", model_id)
            else:
                _unsupported_models.add(model_id)
                logger.info("Model %s unavailable on HF router; trying next fallback.", model_id)

    return None, None


def _cosine_similarity(vec_a: np.ndarray, vec_b: np.ndarray) -> float:
    denom = float(np.linalg.norm(vec_a) * np.linalg.norm(vec_b))
    if denom == 0.0:
        return 0.0
    return float(np.dot(vec_a, vec_b) / denom)


def _token_overlap_score(query: str, document: str) -> float:
    q_tokens = set(re.findall(r"[a-z0-9]+", query.lower()))
    d_tokens = set(re.findall(r"[a-z0-9]+", document.lower()))
    if not q_tokens or not d_tokens:
        return 0.0
    intersection = len(q_tokens & d_tokens)
    return intersection / ((len(q_tokens) ** 0.5) * (len(d_tokens) ** 0.5))


def _local_onnx_filename() -> str:
    machine = platform.machine().lower()
    if machine in ("arm64", "aarch64"):
        return "onnx/model_qint8_arm64.onnx"
    if machine in ("amd64", "x86_64"):
        return "onnx/model_qint8_avx2.onnx"
    return "onnx/model.onnx"


def _load_local_embedder(embed_model: str):
    """Downloads (once) and loads the ONNX export of the HF embedding model.
    Returns (tokenizer, session, input_names) or None if unavailable.
    """
    global _local_embedder, _local_embedder_model, _local_embed_failed
    if _local_embed_failed:
        return None
    if _local_embedder is not None and _local_embedder_model == embed_model:
        return _local_embedder
    with _local_embed_lock:
        if _local_embed_failed:
            return None
        if _local_embedder is not None and _local_embedder_model == embed_model:
            return _local_embedder
        try:
            import onnxruntime as ort
            from tokenizers import Tokenizer

            cache_root = (
                getattr(settings, "HUGGINGFACE_LOCAL_CACHE_DIR", "") or ""
            ).strip()
            safe_name = re.sub(r"[^A-Za-z0-9._-]+", "__", embed_model)
            cache_dir = (
                Path(cache_root)
                if cache_root
                else Path(getattr(settings, "BASE_DIR", Path.cwd())) / ".hf_local_models" / safe_name
            )
            onnx_rel = _local_onnx_filename()
            onnx_path = cache_dir / onnx_rel
            tokenizer_path = cache_dir / "tokenizer.json"
            if not (onnx_path.is_file() and tokenizer_path.is_file()):
                token = (getattr(settings, "HUGGINGFACE_API_TOKEN", "") or "").strip() or None
                snapshot_download(
                    repo_id=embed_model,
                    local_dir=str(cache_dir),
                    allow_patterns=[onnx_rel, "onnx/model.onnx", "tokenizer.json"],
                    token=token,
                )
            if not onnx_path.is_file():
                onnx_path = cache_dir / "onnx/model.onnx"
            tokenizer = Tokenizer.from_file(str(tokenizer_path))
            tokenizer.enable_truncation(max_length=256)
            session = ort.InferenceSession(
                str(onnx_path), providers=["CPUExecutionProvider"]
            )
            _local_embedder = (
                tokenizer,
                session,
                [i.name for i in session.get_inputs()],
            )
            _local_embedder_model = embed_model
            logger.info("Loaded local ONNX embedder %s from %s", embed_model, onnx_path)
            return _local_embedder
        except Exception as exc:
            _local_embed_failed = True
            logger.info("Local ONNX embedder unavailable (%s); using TF-IDF fallback.", type(exc).__name__)
            return None


def _local_embed_texts(texts: list[str], embed_model: str) -> np.ndarray | None:
    if getattr(settings, "HUGGINGFACE_LOCAL_FALLBACK", True) is False:
        return None
    loaded = _load_local_embedder(embed_model)
    if loaded is None:
        return None
    tokenizer, session, input_names = loaded
    try:
        encodings = tokenizer.encode_batch(texts)
        max_len = max(len(e.ids) for e in encodings)
        input_ids = np.zeros((len(encodings), max_len), dtype=np.int64)
        attention_mask = np.zeros((len(encodings), max_len), dtype=np.int64)
        token_type_ids = np.zeros((len(encodings), max_len), dtype=np.int64)
        for row, enc in enumerate(encodings):
            n = len(enc.ids)
            input_ids[row, :n] = enc.ids
            attention_mask[row, :n] = enc.attention_mask
            token_type_ids[row, :n] = enc.type_ids
        feeds: dict[str, Any] = {}
        if "input_ids" in input_names:
            feeds["input_ids"] = input_ids
        if "attention_mask" in input_names:
            feeds["attention_mask"] = attention_mask
        if "token_type_ids" in input_names:
            feeds["token_type_ids"] = token_type_ids
        token_embeddings = session.run(None, feeds)[0]
        mask = attention_mask[:, :, None].astype(np.float32)
        summed = np.sum(token_embeddings * mask, axis=1)
        counts = np.clip(np.sum(mask, axis=1), 1e-9, None)
        return (summed / counts).astype(np.float32)
    except Exception as exc:
        logger.info("Local ONNX embedding failed (%s); using TF-IDF fallback.", type(exc).__name__)
        return None


def semantic_rank_experiences(query: str, experiences: list[Any]) -> dict[str, Any]:
    """
    Ranks experiences using Hugging Face sentence-transformer embeddings when
    HUGGINGFACE_API_TOKEN is configured, with a deterministic cosine token fallback.
    """
    global _hf_cooldown_until, _hf_last_status

    if not query.strip() or not experiences:
        return {
            "model_used": "none",
            "results": [{"experience_id": e.id, "score": 1.0} for e in experiences],
        }

    docs = [
        f"{e.title}. {e.category}. {e.coastal_hub}. {e.description}. Jetty: {e.jetty_meeting_point}"
        for e in experiences
    ]

    client = _get_hf_client()
    embed_model = (
        getattr(settings, "HUGGINGFACE_EMBED_MODEL", "") or "sentence-transformers/all-MiniLM-L6-v2"
    ).strip()

    if client is not None:
        try:
            q_emb = np.array(client.feature_extraction(query, model=embed_model), dtype=np.float32)
            if q_emb.ndim > 1:
                q_emb = q_emb.mean(axis=0)
            scored = []
            for exp, doc in zip(experiences, docs):
                d_emb = np.array(client.feature_extraction(doc, model=embed_model), dtype=np.float32)
                if d_emb.ndim > 1:
                    d_emb = d_emb.mean(axis=0)
                score = _cosine_similarity(q_emb, d_emb)
                scored.append({"experience_id": exp.id, "score": round(score, 4)})
            scored.sort(key=lambda x: x["score"], reverse=True)
            return {"model_used": f"huggingface:{embed_model}", "results": scored}
        except Exception as exc:
            err_msg = str(exc).lower()
            if "402" in err_msg or "payment required" in err_msg:
                _hf_cooldown_until = time.monotonic() + 600.0
                _hf_last_status = "quota_exhausted_402 (using local_coastal_ml_fallback)"
            logger.info("Using local cosine ranking fallback (%s).", type(exc).__name__)

    local_vecs = _local_embed_texts([query, *docs], embed_model)
    if local_vecs is not None and len(local_vecs) == len(docs) + 1:
        q_emb = local_vecs[0]
        scored_local = [
            {"experience_id": e.id, "score": round(float(_cosine_similarity(q_emb, v)), 4)}
            for e, v in zip(experiences, local_vecs[1:])
        ]
        scored_local.sort(key=lambda x: x["score"], reverse=True)
        return {"model_used": f"local_onnx:{embed_model}", "results": scored_local}

    scored = [
        {
            "experience_id": exp.id,
            "score": round(_token_overlap_score(query, doc), 4),
        }
        for exp, doc in zip(experiences, docs)
    ]
    scored.sort(key=lambda x: x["score"], reverse=True)
    return {"model_used": "local_tfidf_cosine_fallback", "results": scored}


def generate_demand_forecast_insight(
    hub_name: str,
    demand_level: str,
    demand_index: float,
    active_boats: int,
    active_guides: int,
    open_requests: int,
    month: int,
    nearest_surplus_hub: str | None = None,
) -> tuple[str, str]:
    season = "Kaskazi peak dry season (calm seas)" if month in (12, 1, 2, 3) else (
        "Kusi southeast monsoon (rougher outer reef)" if month in (5, 6, 7, 8) else "Shoulder marine season"
    )

    client = _get_hf_client()
    hf_model = (getattr(settings, "HUGGINGFACE_MODEL", "") or "Qwen/Qwen2.5-7B-Instruct").strip()

    if client is not None:
        prompt = (
            f"You are PwaniEco AI, a coastal Kenya marine tourism dispatcher. "
            f"Hub: {hub_name}. Status: {demand_level} (Demand Index {demand_index:.1f}/100). "
            f"Active Boats: {active_boats}, Active Guides: {active_guides}, Open Requests: {open_requests}. "
            f"Season: {season}. Nearest surplus hub: {nearest_surplus_hub or 'None'}. "
            f"Write a concise 2-sentence operational recommendation covering provider redistribution and eco-capacity."
        )
        text, model_used = _hf_generate_text(
            client, hf_model, prompt, max_tokens=110, temperature=0.3
        )
        if text and model_used:
            return text, model_used

    if demand_level == "RED":
        redist = (
            f"Redistribute 2 certified vessels/guides from {nearest_surplus_hub} to {hub_name}."
            if nearest_surplus_hub
            else f"Activate standby certified guides in {hub_name} and throttle non-urgent charters."
        )
        return (
            f"{hub_name} is at critical capacity ({demand_index:.0f}/100) during {season} with "
            f"{open_requests} open requests against {active_boats} boats and {active_guides} guides. {redist}",
            "local_coastal_ml_fallback",
        )
    if demand_level == "YELLOW":
        return (
            f"{hub_name} shows rising demand ({demand_index:.0f}/100) in {season}. "
            f"Alert nearby verified captains to keep life-jacket sets ready and cap reef visits within BMU limits.",
            "local_coastal_ml_fallback",
        )
    return (
        f"{hub_name} supply is balanced ({demand_index:.0f}/100) with {active_boats} boats and "
        f"{active_guides} guides available for overflow dispatch during {season}.",
        "local_coastal_ml_fallback",
    )


def generate_allocation_rationale(
    hub_name: str,
    provider_name: str,
    provider_hub: str,
    distance_km: float,
    safety_score: float,
    guest_count: int,
    max_capacity: int,
) -> str:
    client = _get_hf_client()
    hf_model = (getattr(settings, "HUGGINGFACE_MODEL", "") or "Qwen/Qwen2.5-7B-Instruct").strip()
    if client is not None:
        prompt = (
            f"In one clear sentence, explain why PwaniEco AI matched provider {provider_name} "
            f"(based in {provider_hub}, {distance_km:.1f} km from {hub_name}, safety score {safety_score}/5, "
            f"capacity {max_capacity} guests) for a {guest_count}-guest eco-tourism booking."
        )
        text, _ = _hf_generate_text(
            client, hf_model, prompt, max_tokens=75, temperature=0.2
        )
        if text:
            return text

    return (
        f"Matched {provider_name} ({provider_hub}, {distance_km:.1f} km from {hub_name}) via OR-Tools "
        f"with {safety_score:.1f}/5 safety certification and {max_capacity}-guest vessel capacity."
    )


def generate_whatsapp_briefing(
    experience_title: str,
    coastal_hub: str,
    jetty_pin: str,
    time_slot: str,
    safety_gear: str,
) -> str:
    client = _get_hf_client()
    hf_model = (getattr(settings, "HUGGINGFACE_MODEL", "") or "Qwen/Qwen2.5-7B-Instruct").strip()
    if client is not None:
        prompt = (
            f"Write a short 2-sentence coastal Kenya pre-departure WhatsApp briefing for '{experience_title}' "
            f"in {coastal_hub} departing from {jetty_pin} at {time_slot}. Mention tide check and gear: {safety_gear}."
        )
        text, _ = _hf_generate_text(
            client, hf_model, prompt, max_tokens=85, temperature=0.3
        )
        if text:
            return text

    return (
        f"Arrive 15 mins early at {jetty_pin} ({time_slot}) to sync with local tide tables. "
        f"Confirmed gear: {safety_gear}; use reef-safe sunscreen to protect BMU coral zones."
    )
