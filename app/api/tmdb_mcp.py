from fastapi import HTTPException, Request, APIRouter
import httpx
from dotenv import load_dotenv
from app.agent.graph import cinema_agent
from app.services.tmdb_client import fetch_trending, search_titles, fetch_recommendations
from pydantic import BaseModel

load_dotenv()

router = APIRouter()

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
            "items": response.get('items') or [],
            "outro": response.get('outro')
        }
    except Exception as e:
        raise HTTPException(500, f"Agent Invoke error: {str(e)}")


def _tmdb_http_error(e: httpx.HTTPError) -> HTTPException:
    status = e.response.status_code if isinstance(e, httpx.HTTPStatusError) else 502
    return HTTPException(status, "TMDB api error, please check the api")


@router.get("/trending/{media_type}")
async def get_trending(media_type: str, request: Request):
    try:
        return {"status": "success", **await fetch_trending(media_type, dict(request.query_params))}
    except httpx.HTTPError as e:
        raise _tmdb_http_error(e)


@router.get("/search-movie/{movie_name}")
async def search_movie(movie_name: str):
    try:
        return {"status": "success", **await search_titles(movie_name)}
    except httpx.HTTPError as e:
        raise _tmdb_http_error(e)


@router.get("/recommendation/{title}")
async def get_similar_recommendations(title: str):
    try:
        return {"status": "success", **await fetch_recommendations(title)}
    except httpx.HTTPError as e:
        raise _tmdb_http_error(e)
