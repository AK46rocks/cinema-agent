import re
from datetime import date
from difflib import SequenceMatcher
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
        # TMDB user score out of 10; hidden when too few people voted for it to mean anything
        "rating": round(raw["vote_average"], 1) if (raw.get("vote_count") or 0) >= 10 and raw.get("vote_average") else None,
    }


def to_items(results: list, media_type: str | None = None, limit: int = 10) -> list:
    items = [to_item(r, media_type) for r in results]
    return [i for i in items if i and i["poster"]][:limit]


def _short(text: str | None, limit: int) -> str:
    text = text or "No plot provided."
    return text if len(text) <= limit else text[: limit - 3] + "..."


# ---------- ranking helpers ----------

PRIOR_SCORE = 6.5     # roughly the average TMDB user score across all titles
PRIOR_VOTES = 300     # how many votes it takes before a title's own score outweighs the prior
MIN_VOTES = 150       # filmography entries below this are only used to fill up a short list


def weighted_rating(avg: float | None, votes: int | None) -> float:
    """IMDb-style Bayesian average: (v/(v+m))*R + (m/(v+m))*C.

    A 10.0 from 3 votes is pulled towards the global average, while an 8.4 from 40,000 votes
    stays close to 8.4 - so the ranking rewards titles that are both well rated AND widely seen.
    """
    avg, votes = avg or 0.0, votes or 0
    return (votes / (votes + PRIOR_VOTES)) * avg + (PRIOR_VOTES / (votes + PRIOR_VOTES)) * PRIOR_SCORE


def _words(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).split())


def _relevance(query: str, r: dict) -> float:
    """0..1 - how closely a result's title matches what the user typed."""
    q = _words(query)
    best = 0.0
    for key in ("title", "name", "original_title", "original_name"):
        t = _words(r.get(key))
        if not t:
            continue
        score = SequenceMatcher(None, q, t).ratio()
        if t == q:
            score = 1.0
        elif t.startswith(q):
            score = max(score, 0.9)
        best = max(best, score)
    return best


def rank_titles(query: str, results: list) -> list:
    """Closest title match first, then by popularity; drops fan edits / 'making of' noise."""
    titles = [r for r in results if r.get("media_type") in ("movie", "tv")]
    relevant = [r for r in titles if _relevance(query, r) >= 0.45] or titles
    established = [r for r in relevant if (r.get("vote_count") or 0) >= 20] or relevant
    return sorted(
        established,
        key=lambda r: (round(_relevance(query, r), 1), r.get("popularity") or 0),
        reverse=True,
    )


# ---------- the operations the agent nodes need ----------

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
    raw = data.get("results", [])
    people = [r for r in raw if r.get("media_type") == "person"][:2]
    titles = rank_titles(query, raw)[:5]

    blocks = []
    for r in people:
        known_for = ", ".join(
            f"Type: {k.get('media_type')}| Title: {k.get('title') or k.get('name')}"
            f"|Overview: {k.get('overview')}|Release date: {k.get('release_date') or k.get('first_air_date')}"
            for k in r.get("known_for", [])
        )
        blocks.append(f"Name: {r.get('name')}| Profession: {r.get('known_for_department')}| Known for: {known_for}")
    for r in titles:
        blocks.append(
            f"Title: {r.get('title') or r.get('name')}|Overview: {r.get('overview')}"
            f"|Release date: {r.get('release_date') or r.get('first_air_date')}"
            f"|User score: {r.get('vote_average')} ({r.get('vote_count')} votes)"
        )
    return {"data": "\n\n".join(blocks) or "No results found.", "items": to_items(titles)}


# ---------- people: real filmographies instead of title text matches ----------

NOISE_GENRES = {99, 10763, 10764, 10767}   # documentary, news, reality, talk shows
WRITER_JOBS = {"Writer", "Screenplay", "Story", "Novel", "Characters"}


def _detect_role(query: str, person: dict) -> str:
    q = query.lower()
    if re.search(r"\bdirect\w*", q):
        return "director"
    if re.search(r"\b(wrote|written|writer|screenplay)\b", q):
        return "writer"
    if re.search(r"\b(act\w*|star\w*|cast|played|role|(movies|films|shows|series) with)\b", q):
        return "cast"
    return {"Directing": "director", "Writing": "writer"}.get(person.get("known_for_department"), "cast")


def _detect_media(query: str) -> str | None:
    q = query.lower()
    if re.search(r"\b(tv|series|shows?|dramas?)\b", q):
        return "tv"
    if re.search(r"\b(films?|movies?)\b", q):
        return "movie"
    return None


async def find_person(argument: str | None, query: str) -> dict | None:
    """Return the TMDB person the user is asking about, or None for ordinary title questions.

    Guard against "Oppenheimer" the film being mistaken for a person: the person's full name must
    appear in the question (or be exactly what the router extracted).
    """
    if not argument:
        return None
    data = await tmdb_get("/search/person", ttl=SEARCH_TTL, query=argument, include_adult="false")
    arg_words, q_words = _words(argument), f" {_words(query)} "
    for p in data.get("results", [])[:5]:
        name = _words(p.get("name"))
        if name and (name == arg_words or f" {name} " in q_words):
            return p
    return None


async def fetch_filmography(argument: str | None, query: str, limit: int = 5) -> dict | None:
    """Top `limit` titles by (or with) a person, ranked by weighted audience rating. None if no such person."""
    person = await find_person(argument, query)
    if not person:
        return None

    role = _detect_role(query, person)
    media = _detect_media(query)
    credits = await tmdb_get(f"/person/{person['id']}/combined_credits", ttl=SEARCH_TTL)

    if role == "director":
        pool = [c for c in credits.get("crew", []) if c.get("job") == "Director"]
    elif role == "writer":
        pool = [c for c in credits.get("crew", []) if c.get("job") in WRITER_JOBS]
    else:
        # drop "Self" / "Himself" appearances: talk shows, award shows, documentaries
        pool = [c for c in credits.get("cast", []) if "self" not in (c.get("character") or "").lower()]

    today, seen, cleaned = date.today().isoformat(), set(), []
    for c in pool:
        key = (c.get("media_type"), c.get("id"))
        released = c.get("release_date") or c.get("first_air_date") or ""
        if (
            key in seen
            or c.get("media_type") not in ("movie", "tv")
            or (media and c["media_type"] != media)
            or not c.get("poster_path")
            or not released or released > today                 # unreleased / undated
            or NOISE_GENRES & set(c.get("genre_ids") or [])
        ):
            continue
        seen.add(key)
        cleaned.append(c)

    score = lambda c: weighted_rating(c.get("vote_average"), c.get("vote_count"))
    established = sorted((c for c in cleaned if (c.get("vote_count") or 0) >= MIN_VOTES), key=score, reverse=True)
    others = sorted((c for c in cleaned if (c.get("vote_count") or 0) < MIN_VOTES),
                    key=lambda c: c.get("vote_count") or 0, reverse=True)
    top = (established + others)[:limit]
    if not top:
        return None

    lines = [
        f"- {c.get('title') or c.get('name')} ({(c.get('release_date') or c.get('first_air_date') or '')[:4]})"
        f" - user score {c.get('vote_average')}/10 from {c.get('vote_count')} votes"
        for c in top
    ]
    return {
        "data": f"Top titles {role} credits for {person['name']}, best first:\n" + "\n".join(lines),
        "items": to_items(top, limit=limit),
        "person": {"name": person["name"], "role": role, "media": media},
    }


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
