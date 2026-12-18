import asyncio
import json
import os
import re
import shutil
from datetime import date, timedelta
from google import genai
from google.genai import types
from app.core.config import settings
from app.agent.state import RouterOutput, AgentState, Intent
from app.constant.prompts import llm_instruction
from app.core.cache import TTLCache
from app.services.tmdb_client import fetch_trending, search_titles, fetch_recommendations, fetch_filmography

# The local ChromaDB archive is optional: set USE_CHROMA=0 (as the Lambda image does) to answer
# from TMDB only. It also falls back to TMDB-only if chromadb isn't installed or fails to load.
collection = None
if os.getenv("USE_CHROMA", "1") != "0":
    try:
        import chromadb

        _CHROMA_SRC = "./chroma_db_store"
        CHROMA_PATH = os.getenv("CHROMA_PATH", _CHROMA_SRC)  # must be writable (SQLite)
        if CHROMA_PATH != _CHROMA_SRC and not os.path.exists(CHROMA_PATH):
            shutil.copytree(_CHROMA_SRC, CHROMA_PATH)
        collection = chromadb.PersistentClient(path=CHROMA_PATH).get_collection("movie_collection")
    except Exception as e:
        print("ChromaDB disabled, using TMDB only:", e)

llm_client = genai.Client(api_key=settings.GEMINI_API_KEY)

model="gemini-3.1-flash-lite"

_router_cache = TTLCache(ttl=3600, maxsize=500)

def router_node(state: AgentState) -> dict:

    user_query = state["user_query"]

    cache_key = " ".join(user_query.lower().split())   # "Trending  Netflix" == "trending netflix"
    cached = _router_cache.get(cache_key)
    if cached is not None:
        return dict(cached)

    prompt = f"USER_QUERY:{user_query}"
    system_instruction = llm_instruction

    response = llm_client.models.generate_content(
        model=model,
        contents= prompt,
        config= types.GenerateContentConfig(
            system_instruction= system_instruction,
            response_mime_type='application/json',
            response_schema=RouterOutput,
            temperature=0.0
        )
    )

    print("RESPONSE for INTENT:-", response)

    try:
        parsed_payload = json.loads(response.parsed.discover_params)
    except Exception:
        parsed_payload = {"sort_by": "popularity.desc"} # Safe fallback map
        
    print(f"🎯 Router Identified: {response.parsed.intent.value} | Decoded payload: {parsed_payload}")


    result = {
        "intent": response.parsed.intent.value,
        "extracted_argument":response.parsed.extracted_argument,
        "media_type": response.parsed.media_type,
        "discover_params": parsed_payload
    }
    _router_cache.set(cache_key, result)
    return result

def fetch_analysis_node(state: AgentState) -> str:
    print("INside ANALYSIS")
    analysis_prompt = f"""
    You are an elite film critic and cinema academic. Provide a profound, thematic, 
    and spoiler-filled analysis answering the user's deep query.
    
    USER QUERY: {state.get('user_query')}
    
    Structure your answer beautifully using Markdown:
    - Break down the core meaning or ending clearly.
    - Explain hidden symbols, motifs, or directorial intent.
    - Keep it engaging, intellectual, and completely thorough.

    CRITICAL: If user query is not related to flim/tv show content related, politely refuse to answer and tell you are a Cinema Agent.
    """

    response = llm_client.models.generate_content(
        model=model,
        contents=analysis_prompt,
        config=types.GenerateContentConfig(
            temperature=0.3
        )
    )

    return {
        "final_response": response.text,
        "local_data": "Bypassed archive for internal analytical processing.",
        "live_data": "Bypassed live APIs for internal analytical processing."
    }

DEFAULT_RESULTS, MAX_RESULTS = 5, 20   # TMDB returns 20 results per page

_NUMBER_WORDS = {"three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
                 "twelve": 12, "fifteen": 15, "twenty": 20}
_TITLE_WORDS = r"(?:movies?|films?|shows?|series|titles?|results?|dramas?|kdramas?|anime)"


def _parse_request(query: str) -> tuple[str | None, int]:
    """Pull the release year ("2026", "2010") and result count ("top 6", "10 movies") out of the user's text.

    Done with regexes instead of asking the LLM: it's free, instant and never hallucinates a number.
    """
    q = query.lower()

    year_match = re.search(r"\b(19[5-9]\d|20[0-4]\d)\b", q)
    year = year_match.group(1) if year_match else None

    limit = DEFAULT_RESULTS
    count = re.search(rf"\btop\s+(\d{{1,2}}|{'|'.join(_NUMBER_WORDS)})\b", q) or \
            re.search(rf"\b(\d{{1,2}}|{'|'.join(_NUMBER_WORDS)})\s+(?:\w+\s+){{0,2}}{_TITLE_WORDS}\b", q)
    if count:
        raw = count.group(1)
        limit = int(raw) if raw.isdigit() else _NUMBER_WORDS[raw]
    return year, max(1, min(limit, MAX_RESULTS))


def _recency_tiers(media_type: str, payload: dict) -> list[dict]:
    """Param sets to try, freshest first, for "trending / popular right now" requests.

    TMDB's popularity sort alone surfaces evergreen titles (Sesame Street, WWE Raw...), so for
    popularity-sorted requests we also constrain by date. Requests that sort by votes (all-time /
    top-rated) or already carry their own date filter are left untouched.
    """
    sort_by = str(payload.get("sort_by", "popularity.desc"))
    if not sort_by.startswith("popularity") or any("date" in key for key in payload):
        return [payload]

    today = date.today()
    ago = lambda days: (today - timedelta(days=days)).isoformat()

    if media_type == "movie":
        window = lambda days: {**payload, "primary_release_date.gte": ago(days),
                               "primary_release_date.lte": today.isoformat()}
        return [window(120), window(365), payload]

    airing = lambda days: {**payload, "air_date.gte": ago(days), "air_date.lte": today.isoformat()}
    # 1) new shows with episodes this month, 2) any show with episodes this quarter, 3) no date filter
    return [{**airing(30), "first_air_date.gte": ago(730)}, airing(90), payload]


async def fetch_trending_movies_node(state: AgentState) -> dict:
    print("🔥 [Node: Trending Worker] Fetching live hot charts from TMDB...")

    media_type = state.get("media_type", "movie")
    payload = dict(state.get("discover_params") or {"sort_by": "popularity.desc"})
    year, limit = _parse_request(state.get("user_query", ""))

    if year:
        # An explicit year beats "recent": ask TMDB for exactly that release year
        year_key = "primary_release_year" if media_type == "movie" else "first_air_date_year"
        payload.setdefault(year_key, year)
        tiers = [payload]
    else:
        tiers = _recency_tiers(media_type, payload)

    best = {"data": "No trending data returned.", "items": []}
    for params in tiers:
        try:
            result = await fetch_trending(media_type, params, limit)
        except Exception as e:
            if not best["items"]:
                best["data"] = f"Failed to get trending data: {e}"
            continue
        # keep the best attempt so far; stop at the first tier that returns enough results
        if len(result["items"]) > len(best["items"]) or not best["items"]:
            best = result
        if len(best["items"]) >= limit:
            break

    return {
        "local_data": "Skipped local archive layer for trending data lookup.",
        "live_data": best["data"],
        "items": best["items"],
        "year": year,
        "limit": limit,
    }


async def _person_lookup(state: AgentState) -> dict | None:
    """If the question is about a person ("films Nolan directed", "Tom Hanks movies"), return their
    real filmography as node output. None means "not a person question" -> use the normal title flow."""
    _, limit = _parse_request(state.get("user_query", ""))
    try:
        result = await fetch_filmography(state.get("extracted_argument"), state.get("user_query", ""), limit)
    except Exception as e:
        print("person lookup failed:", e)
        return None
    if not result:
        return None
    return {
        "local_data": "Skipped local archive: answering from the person's TMDB filmography.",
        "live_data": result["data"],
        "items": result["items"],
        "person": result["person"],
        "limit": limit,
    }


async def fetch_movie_info_node(state: AgentState) -> dict:
    query = state.get("extracted_argument")
    print("ARGUMENT_MOVIE_INFO:-", query)

    # The router sometimes files "films directed by X" under MOVIE_INFO, so check for a person first
    person_result = await _person_lookup(state)
    if person_result:
        return person_result

    def chroma_lookup() -> str:
        if collection is None:
            return "No local data found!"
        db_result = collection.query(query_texts=[query], n_results=2, include=["documents"])
        docs = db_result["documents"][0]
        return docs[0] if docs else "No local data found!"

    # ChromaDB (blocking, so run in a thread) and TMDB run at the same time
    local_data, live = await asyncio.gather(
        asyncio.to_thread(chroma_lookup),
        search_titles(query),
        return_exceptions=True,
    )
    if isinstance(local_data, Exception):
        local_data = "No local data found!"
    if isinstance(live, Exception):
        live_data, items = "Failed to get searched movie data from API", []
    else:
        live_data, items = live["data"], live["items"][:3]

    return {"local_data": local_data, "live_data": live_data, "items": items}


async def fetch_actor_info_node(state: AgentState) -> dict:
    query = state.get("extracted_argument")
    print("ARGUMENT_ACTOR_INFO:-", query)

    person_result = await _person_lookup(state)
    if person_result:
        return person_result

    try:
        live_data = (await search_titles(query))["data"]
    except Exception:
        live_data = "Failed to get searched person data"

    return {
        "local_data": "Skipped local archive layer for actor data lookup.",
        "live_data": live_data,
        "items": [],
    }


async def fetch_recommendation_node(state: AgentState) -> dict:
    anchor = state.get("extracted_argument")
    print(f"🧬 [Node: Recommendation Worker] Querying similarity pathways for anchor: '{anchor}'")

    _, limit = _parse_request(state.get("user_query", ""))
    try:
        result = await fetch_recommendations(anchor, limit)
        live_data, items = result["data"], result["items"]
    except Exception as e:
        live_data, items = f"Failed to fetch recommendations: {e}", []

    return {
        "items": items,
        "limit": limit,
        "live_data": live_data,
        "local_data": "Skipped archive layer for dynamic similarity calculation lookup.",
    }


def _trending_intro(state: AgentState) -> str:
    params = state.get("discover_params") or {}
    sort_by = str(params.get("sort_by", "popularity.desc"))
    kind = "TV shows" if state.get("media_type") == "tv" else "movies"
    n = len(state.get("items") or [])
    year = state.get("year")

    if year:
        return f"Here are the top {n} {kind} from {year}:"
    if sort_by.startswith("vote_average"):
        return f"Here are the top {n} highest-rated {kind}:"
    if sort_by.startswith("vote_count"):
        return f"Here are the top {n} all-time most popular {kind}:"
    return f"Here are the top {n} {kind} that are popular right now:"


def _outro(state: AgentState) -> str:
    """Closing note under the list, like ChatGPT/Claude add after a list answer."""
    items = state.get("items") or []
    asked = state.get("limit") or DEFAULT_RESULTS
    kind = "TV shows" if state.get("media_type") == "tv" else "movies"
    year = state.get("year")
    params = state.get("discover_params") or {}
    sort_by = str(params.get("sort_by", "popularity.desc"))

    if state.get("intent") == Intent.RECOMMENDATION:
        text = f"These were the top {len(items)} picks similar to your title, based on TMDB recommendations."
    elif year:
        text = f"These were the top {len(items)} {kind} from {year}, ranked by popularity on TMDB."
    elif sort_by.startswith("vote_average"):
        text = f"These were the highest-rated {kind}, ranked by TMDB user rating."
    elif sort_by.startswith("vote_count"):
        text = f"These were the all-time most popular {kind}, ranked by number of TMDB votes."
    else:
        text = f"These were the {kind} trending right now, ranked by current popularity on TMDB."

    if len(items) < asked:
        text += f" I could only find {len(items)} matching your request."
    return text + " Tap **Watch** to open any title, or ask me for a different year, genre or number of results."


def _person_intro(state: AgentState) -> str:
    person, n = state["person"], len(state.get("items") or [])
    kind = {"movie": "films", "tv": "TV shows"}.get(person.get("media"), "titles")
    by = {"director": "directed by", "writer": "written by"}.get(person["role"], "starring")
    return f"Here are the top {n} {kind} {by} {person['name']}:"


def _person_outro(state: AgentState) -> str:
    asked, n = state.get("limit") or DEFAULT_RESULTS, len(state.get("items") or [])
    text = (
        "These are ranked by TMDB's weighted audience rating: the average user score, adjusted for how many "
        "people voted, so a title with a handful of votes can't outrank a widely loved one."
    )
    if n < asked:
        text += f" I could only find {n} released titles that fit."
    return text + " Tap **Watch** to open any title, or ask for a different number or role (e.g. \"top 10\", \"as an actor\")."


def final_compute_node(state: AgentState) -> dict:
    items = state.get("items") or []

    # Person questions: cards come from the person's real filmography, and the text is generated from
    # that same list (templated), so the answer and the cards can never disagree.
    if state.get("person") and items:
        return {"final_response": _person_intro(state), "outro": _person_outro(state)}

    # Trending lists are rendered as cards by the frontend; the intro is templated, which
    # skips an LLM round-trip (faster, cheaper) and can't refuse or mangle the list.
    if state.get("intent") == Intent.TRENDING and items:
        return {"final_response": _trending_intro(state), "outro": _outro(state)}

    cards_note = ""
    if items and state.get("intent") == Intent.RECOMMENDATION:
        cards_note = (
            "\n    The user's screen already shows a card for each title (poster, year, summary, Watch button). "
            "Do NOT list the titles again; write 1-2 friendly sentences on why they fit."
        )

    # Tell the model what the live data actually is. TMDB results carry no hint of the
    # filters the router applied (network, genre, language...), so without this the model
    # cannot tell that the list already answers "trending on Netflix" and refuses.
    request_context = (
        f"Detected intent: {state.get('intent')}; media type: {state.get('media_type')}; "
        f"subject: {state.get('extracted_argument')}; "
        f"TMDB filters applied: {state.get('discover_params')}."
    )

    final_prompt = f"""
    You are an expert movie guide. Answer the user's question using ONLY the movie context provided below.
    If the answer cannot be found in the context, politely state that you don't know based on the provided dataset.

    HOW THE DATA WAS FETCHED:
    {request_context}
    The LIVE DATA below was fetched from TMDB using exactly these filters, sorted as requested, so treat it as
    the direct answer to the user's request (TMDB network id 213 = Netflix, 1024 = Amazon Prime Video;
    popularity.desc = currently trending/popular). Do not say the list is unrelated just because
    the entries themselves do not mention the filter.{cards_note}

    LOCAL ARCHIVE:
    {state.get('local_data')}

    LIVE DATA ATTAINED:
    {state.get('live_data')}

    USER QUERY: {state.get('user_query')}

    CRITICAL: If user query is not related to film/tv show content, politely refuse to answer and tell you are a Cinema Agent.
    """

    system_instruction = "If the data contains duplicate titles, merge them into a single, comprehensive entry."

    print("FINAL:-",final_prompt)
    final_response = llm_client.models.generate_content(
        model=model, 
        contents=final_prompt, 
        config=types.GenerateContentConfig(
            system_instruction=system_instruction
        )
    )

    outro = _outro(state) if items and state.get("intent") == Intent.RECOMMENDATION else None
    return {"final_response": final_response.text, "outro": outro}