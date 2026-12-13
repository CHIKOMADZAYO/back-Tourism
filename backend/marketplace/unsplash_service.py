import logging

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

UNSPLASH_SEARCH_URL = "https://api.unsplash.com/search/photos"

HUB_SEARCH_TERMS = {
    "MOMBASA": "Mombasa Kenya coast",
    "DIANI": "Diani beach Kenya",
    "WATAMU": "Watamu beach Kenya",
    "KILIFI": "Kilifi creek sailboat",
    "MALINDI": "Malindi beach Kenya",
    "LAMU": "Lamu island dhow",
}

CATEGORY_SEARCH_TERMS = {
    "BOAT_CHARTER": "traditional dhow sailboat ocean",
    "GUIDED_TOUR": "old town walking tour africa",
    "REEF_SNORKEL": "snorkeling coral reef",
    "MANGROVE_ECO": "mangrove forest canoe",
}


def is_configured() -> bool:
    return bool(getattr(settings, "UNSPLASH_ACCESS_KEY", ""))


def _clean_cdn_url(raw_url: str, width: int, quality: int) -> str:
    base = (raw_url or "").split("?")[0]
    if not base:
        return ""
    return f"{base}?w={width}&q={quality}&fm=webp&fit=crop"


def search_photos(query: str, per_page: int = 6, orientation: str = "landscape") -> list[dict]:
    """Search Unsplash photos. Returns [] when unconfigured or on API failure."""
    key = getattr(settings, "UNSPLASH_ACCESS_KEY", "")
    if not key or not query.strip():
        return []
    try:
        response = requests.get(
            UNSPLASH_SEARCH_URL,
            headers={"Authorization": f"Client-ID {key}", "Accept-Version": "v1"},
            params={
                "query": query,
                "per_page": per_page,
                "orientation": orientation,
                "content_filter": "high",
            },
            timeout=20,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        logger.warning("Unsplash search failed for %r: %s", query, exc)
        return []

    results = []
    for photo in response.json().get("results", []):
        urls = photo.get("urls", {})
        user = photo.get("user", {})
        clean_url = _clean_cdn_url(urls.get("raw", ""), 1200, 80)
        if not clean_url:
            continue
        results.append(
            {
                "id": photo.get("id", ""),
                "url": clean_url,
                "thumb": _clean_cdn_url(urls.get("raw", ""), 400, 60),
                "photographer": user.get("name", ""),
                "photographer_url": (user.get("links") or {}).get("html", ""),
                "alt": photo.get("alt_description") or "",
            }
        )
    return results


def photo_url_for_experience(coastal_hub: str, category: str, title: str = "") -> str:
    hub_term = HUB_SEARCH_TERMS.get((coastal_hub or "").upper(), "")
    category_term = CATEGORY_SEARCH_TERMS.get(category, "")
    queries = []
    if title.strip():
        queries.append(title.strip())
    if category_term and hub_term:
        queries.append(f"{category_term} {hub_term}")
    queries.extend([category_term, hub_term, "Kenya coast beach"])
    seen = set()
    for query in queries:
        if not query or query in seen:
            continue
        seen.add(query)
        results = search_photos(query, per_page=3)
        if results:
            return results[0]["url"]
    return ""


def fill_missing_experience_images(limit=None, dry_run=False, log=print):
    """Fill blank Experience.image_url values from Unsplash. Returns (checked, updated)."""
    from .models import Experience

    queryset = Experience.objects.filter(image_url="").order_by("id")
    if limit:
        queryset = queryset[:limit]
    checked = 0
    updated = 0
    for experience in queryset:
        checked += 1
        url = photo_url_for_experience(experience.coastal_hub, experience.category, experience.title)
        if not url:
            log(f"  no photo found for #{experience.id} {experience.title!r} ({experience.coastal_hub})")
            continue
        if dry_run:
            log(f"  [dry-run] #{experience.id} {experience.title!r} -> {url}")
        else:
            experience.image_url = url[:280]
            experience.save(update_fields=["image_url"])
            log(f"  #{experience.id} {experience.title!r} -> {url}")
        updated += 1
    return checked, updated
