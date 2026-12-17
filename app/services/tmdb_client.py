import httpx
from app.core.cache import TTLCache
from app.core.config import settings

BASE_URL = "https://api.themoviedb.org/3"
IMAGE_BASE = "https://image.tmdb.org/t/p/w342"

# One shared client = connection pooling / keep-alive instead of a new TLS handshake per request
client = httpx.AsyncClient(base_url=BASE_URL, timeout=15.0)

_cache = TTLCache(ttl=600, maxsize=500)

TRENDING_TTL = 600    # 10 min: trending lists change slowly
SEARCH_TTL = 3600     # 1 h: title/person metadata is basically static


async def tmdb_get(path: str, ttl: float = 600, **params) -> dict:
    """GET a TMDB endpoint, served from the cache when the same call was made recently."""
    key = (path, tuple(sorted(params.items())))
    cached = _cache.get(key)
    if cached is not None:
        return cached

    response = await client.get(path, params={**params, "api_key": settings.TMDB_API_KEY})
    response.raise_for_status()
    data = response.json()
    _cache.set(key, data, ttl)
    return data


# ---------- helpers: raw TMDB object -> compact card for the frontend ----------

def to_item(raw: dict, media_type: str | None = None) -> dict | None:
    media_type = media_type or raw.get("media_type")
    if media_type not in ("movie", "tv") or not raw.get("id"):
        return None
    overview = raw.get("overview") or "No description available."
    if len(overview) > 220:
        overview = overview[:217].rstrip() + "..."
    release = raw.get("release_date") or raw.get("first_air_date") or ""
    return {
        "id": raw["id"],
        "media_type": media_type,
        "title": raw.get("title") or raw.get("name") or "Unknown Title",
        "year": release[:4] or None,
        "overview": overview,
        "poster": f"{IMAGE_BASE}{raw['poster_path']}" if raw.get("poster_path") else None,
    }


def to_items(results: list, media_type: str | None = None, limit: int = 10) -> list:
    items = [to_item(r, media_type) for r in results]
    return [i for i in items if i and i["poster"]][:limit]


def _short(text: str | None, limit: int) -> str:
    text = text or "No plot provided."
    return text if len(text) <= limit else text[: limit - 3] + "..."


# ---------- the three operations the agent nodes need ----------

async def fetch_trending(media_type: str, params: dict, limit: int = 10) -> dict:
    data = await tmdb_get(f"/discover/{media_type}", ttl=TRENDING_TTL, **params)
    results = data.get("results", [])

    title_key = "title" if media_type == "movie" else "name"
    date_key = "release_date" if media_type == "movie" else "first_air_date"
    lines = [
        f"- **{r.get(title_key, 'Unknown Title')}** ({r.get(date_key, 'N/A')}) \n Plot: {_short(r.get('overview'), 140)}"
        for r in results[:limit]
    ]
    return {"data": "\n".join(lines) or "No results found.", "items": to_items(results, media_type, limit)}


async def search_titles(query: str) -> dict:
    data = await tmdb_get(
        "/search/multi", ttl=SEARCH_TTL,
        query=query, language="en-US", page=1, include_adult="true",
    )
    results = data.get("results", [])[:5]

    blocks = []
    for r in results:
        if r.get("media_type") == "person":
            known_for = ", ".join(
                f"Type: {k.get('media_type')}| Title: {k.get('title') or k.get('name')}"
                f"|Overview: {k.get('overview')}|Release date: {k.get('release_date') or k.get('first_air_date')}"
                for k in r.get("known_for", [])
            )
            blocks.append(f"Name: {r.get('name')}| Profession: {r.get('known_for_department')}| Known for: {known_for}")
        else:
            blocks.append(
                f"Title: {r.get('title') or r.get('name')}|Overview: {r.get('overview')}"
                f"|Release date: {r.get('release_date') or r.get('first_air_date')}"
            )
    return {"data": "\n\n".join(blocks) or "No results found.", "items": to_items(results)}


async def fetch_recommendations(title: str, limit: int = 5) -> dict:
    search = await tmdb_get("/search/multi", ttl=SEARCH_TTL, query=title)
    hits = [r for r in search.get("results", []) if r.get("media_type") in ("movie", "tv")]
    if not hits:
        return {"data": f"Could not find an anchor asset matching '{title}'.", "items": []}

    anchor = hits[0]
    media_type = anchor["media_type"]
    recs = (await tmdb_get(f"/{media_type}/{anchor['id']}/recommendations", ttl=SEARCH_TTL)).get("results", [])
    if not recs:
        return {"data": f"No similar recommendations found for {title}.", "items": []}

    title_key = "title" if media_type == "movie" else "name"
    date_key = "release_date" if media_type == "movie" else "first_air_date"
    lines = [
        f"- **{r.get(title_key, 'Unknown Title')}** ({r.get(date_key, 'N/A')})\n"
        f"  Why: Similar tone to {title}. Plot: {_short(r.get('overview'), 120)}"
        for r in recs[:limit]
    ]
    return {"data": "\n".join(lines), "items": to_items(recs, media_type, limit)}
