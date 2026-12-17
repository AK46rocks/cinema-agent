import asyncio
import chromadb
import json
from datetime import date, timedelta
from google import genai
from google.genai import types
from app.core.config import settings
from app.agent.state import RouterOutput, AgentState, Intent
from app.constant.prompts import llm_instruction
from app.core.cache import TTLCache
from app.services.tmdb_client import fetch_trending, search_titles, fetch_recommendations

chroma_client = chromadb.PersistentClient(path="./chroma_db_store")
collection = chroma_client.get_collection('movie_collection')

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
    payload = state.get("discover_params") or {"sort_by": "popularity.desc"}

    best = {"data": "No trending data returned.", "items": []}
    for params in _recency_tiers(media_type, payload):
        try:
            result = await fetch_trending(media_type, params)
        except Exception as e:
            if not best["items"]:
                best["data"] = f"Failed to get trending data: {e}"
            continue
        # keep the best attempt so far; stop at the first tier that returns enough results
        if len(result["items"]) > len(best["items"]) or not best["items"]:
            best = result
        if len(best["items"]) >= 5:
            break

    return {
        "local_data": "Skipped local archive layer for trending data lookup.",
        "live_data": best["data"],
        "items": best["items"],
    }


async def fetch_movie_info_node(state: AgentState) -> dict:
    query = state.get("extracted_argument")
    print("ARGUMENT_MOVIE_INFO:-", query)

    def chroma_lookup() -> str:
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

    try:
        result = await fetch_recommendations(anchor)
        live_data, items = result["data"], result["items"]
    except Exception as e:
        live_data, items = f"Failed to fetch recommendations: {e}", []

    return {
        "items": items,
        "live_data": live_data,
        "local_data": "Skipped archive layer for dynamic similarity calculation lookup.",
    }


def _trending_intro(state: AgentState) -> str:
    params = state.get("discover_params") or {}
    sort_by = str(params.get("sort_by", "popularity.desc"))
    kind = "TV shows" if state.get("media_type") == "tv" else "movies"
    if sort_by.startswith("vote_average"):
        return f"Here are the highest-rated {kind} I found:"
    if sort_by.startswith("vote_count"):
        return f"Here are the all-time most popular {kind}:"
    return f"Here are the {kind} that are popular right now:"


def final_compute_node(state: AgentState) -> dict:
    items = state.get("items") or []

    # Trending lists are rendered as cards by the frontend; the intro is templated, which
    # skips an LLM round-trip (faster, cheaper) and can't refuse or mangle the list.
    if state.get("intent") == Intent.TRENDING and items:
        return {"final_response": _trending_intro(state)}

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

    return {"final_response": final_response.text}