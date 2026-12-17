from fastapi import HTTPException, Request, APIRouter
import httpx
from dotenv import load_dotenv
from app.core.config import settings
from app.agent.graph import cinema_agent
from pydantic import BaseModel

load_dotenv()

router = APIRouter()

TMDB_API = settings.TMDB_API_KEY
BASE_URL = "https://api.themoviedb.org/3"

IMAGE_BASE = "https://image.tmdb.org/t/p/w342"

def to_item(raw: dict, media_type: str | None = None) -> dict | None:
    """Turn a raw TMDB movie/tv object into the compact card the frontend renders."""
    media_type = media_type or raw.get("media_type")
    if media_type not in ("movie", "tv") or not raw.get("id"):
        return None
    overview = raw.get("overview") or "No description available."
    if len(overview) > 160:
        overview = overview[:157].rstrip() + "..."
    date = raw.get("release_date") or raw.get("first_air_date") or ""
    return {
        "id": raw["id"],
        "media_type": media_type,
        "title": raw.get("title") or raw.get("name") or "Unknown Title",
        "year": date[:4] or None,
        "overview": overview,
        "poster": f"{IMAGE_BASE}{raw['poster_path']}" if raw.get("poster_path") else None,
    }

def to_items(results: list, media_type: str | None = None, limit: int = 10) -> list:
    items = [to_item(r, media_type) for r in results]
    return [i for i in items if i and i["poster"]][:limit]

class ChatRequest(BaseModel):
    user_query: str


@router.post("/chat")
async def get_chat(payload: ChatRequest):
    if payload.user_query == "":
        raise HTTPException(401,"User Query Empty")
    
    try:
        #Invoke Ai Agent
        response = await cinema_agent.ainvoke({"user_query": payload.user_query})

        return {
            "status":"success",
            "reponse":response.get('final_response'),
            "response":response.get('final_response'),
            "intent": response.get('intent'),
            "items": response.get('items') or []
        }
    except Exception as e:
        raise HTTPException(500, f"Agent Invoke error: {str(e)}")

@router.get('/trending/{media_type}')
async def getTrending(media_type:str, request: Request):
    async with httpx.AsyncClient() as httpClient:

        #Query Params
        # query_params = {**request.query_params,"api_key":TMDB_API}
        query_params = request.query_params
        print("query_params: ",query_params)
        print("media_type: ",media_type)

        response = await httpClient.get(
                f"{BASE_URL}/discover/{media_type}?api_key={TMDB_API}&{query_params}"
            )
        
        print("TMDB response---------",response)
        
        if(response.status_code != 200):
            raise HTTPException(status_code=response.status_code, detail="TMDB api error, please check the api")
        
        data = response.json()
         
        if not data:
            return {"status":"failed","data":"None"}

        trending_movie_block = []

        title_key = "title" if media_type == "movie" else "name"
        date_key = "release_date" if media_type == "movie" else "first_air_date"
        
        for movie in data['results'][:10]:

            title = movie.get(title_key, "Unknown Title")
            date = movie.get(date_key, "N/A")
            overview = movie.get("overview", "No Plot overview found.")

            if len(overview) > 140:
                overview = overview[:137] + "..."

            movie_summary = f"- **{title}** ({date}) \n Plot: {overview}"
            trending_movie_block.append(movie_summary)
        
        clean_payload = '\n'.join(trending_movie_block)
        print("T:-",clean_payload)
        
        return {
            "status":"success",
            "data": clean_payload,
            "items": to_items(data['results'], media_type),
        }

@router.get("/search-movie/{movie_name}")
async def search_movie(movie_name: str):
    async with httpx.AsyncClient() as httpClient:
        try:
            response = await httpClient.get(
                f"{BASE_URL}/search/multi",
                params={"api_key":TMDB_API,
                        "query":movie_name,
                        "language":"en-US",
                        "page":"1",
                        "include_adult":"true"
                        }
            )

            data = response.json()
            search_block = []

            for movie in data['results'][:5]:
                if movie["media_type"] == "person":
                    known_for = ''
                    for content in movie['known_for']:
                        known_for += f"Type: {content.get('media_type')}| Title: {content.get('title') or content.get('name')}|Overview: {content.get('overview')}|Release date: {content.get('release_date') or content.get('first_air_date')},"
                    
                    person_data = f"Name: {movie['name']}| Profession: {movie['known_for_department']}| Known for: {known_for}"
                    search_block.append(person_data)
                else:
                    movie_summary = f"Title: {movie.get('title') or movie.get('name')}|Overview: {movie.get('overview')}|Release date: {movie.get('release_date') or movie.get('first_air_date')}"
                    search_block.append(movie_summary)
            
            return {
                "status":"success",
                "data": '\n\n'.join(search_block),
                "items": to_items(data['results'][:5]),
            }

        except HTTPException as e:
            raise HTTPException(status_code=e.status_code, detail="TMDB api error!")

@router.get('/recommendation/{title}')
async def get_similar_recommendations(title: str):

    async with httpx.AsyncClient() as httpClient:
        # Step A: Search for the title first to capture its true TMDB ID and Media Type
        search_response = await httpClient.get(
            f"{BASE_URL}/search/multi?api_key={TMDB_API}&query={title}"
        )
        search_data = search_response.json()
        
        results = search_data.get("results", [])
        if not results:
            return {"status": "failed", "data": f"Could not find an anchor asset matching '{title}'."}
            
        # Extract metadata from the top search match
        anchor_id = results[0].get("id")
        media_type = results[0].get("media_type", "movie") # fallback to movie
        
        # Step B: Hit the official TMDB Recommendations API based on the type
        rec_url = f"{BASE_URL}/{media_type}/{anchor_id}/recommendations?api_key={TMDB_API}"
        rec_response = await httpClient.get(rec_url)
        
        if rec_response.status_code != 200:
            raise HTTPException(status_code=rec_response.status_code, detail="TMDB Rec API Error")
            
        rec_data = rec_response.json()
        rec_results = rec_data.get("results", [])
        
        if not rec_results:
            return {"status": "success", "data": f"No similar recommendations found for {title}."}
            
        # Step C: Parse and optimize tokens down to a clean Markdown bullet list
        rec_block = []
        title_key = "title" if media_type == "movie" else "name"
        date_key = "release_date" if media_type == "movie" else "first_air_date"
        
        for item in rec_results[:5]: # Limit to top 5 recommendations to preserve token counts
            item_title = item.get(title_key, "Unknown Title")
            item_date = item.get(date_key, "N/A")
            overview = item.get("overview", "No plot provided.")
            
            if len(overview) > 120:
                overview = overview[:117] + "..."
                
            rec_block.append(f"- **{item_title}** ({item_date})\n  Why: Similar tone to {title}. Plot: {overview}")
            
        return {
            "status": "success",
            "data": "\n".join(rec_block),
            "items": to_items(rec_results, media_type, limit=5),
        }
