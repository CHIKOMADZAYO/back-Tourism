import logging
import re
import time
from typing import Any
import numpy as np
from django.conf import settings
from huggingface_hub import InferenceClient

logger = logging.getLogger(__name__)

DEFAULT_CHAT_FALLBACK_MODELS = (
    "Qwen/Qwen2.5-7B-Instruct",
    "meta-llama/Llama-3.1-8B-Instruct",
)

# Process-level circuit breaker to avoid repeated 402/unsupported-model calls per request loop
_hf_cooldown_until: float = 0.0
_hf_last_status: str = "unconfigured"
_unsupported_models: set[str] = set()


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
