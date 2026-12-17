#create Interface like state
from typing import TypedDict, Optional
from pydantic import BaseModel
from enum import Enum

class Intent(str, Enum):
    TRENDING = "TRENDING",
    MOVIE_INFO = "MOVIE_INFO",
    ACTOR_INFO = "ACTOR_INFO"
    ANALYSIS = "ANALYSIS"
    RECOMMENDATION = "RECOMMENDATION"

class RouterOutput(BaseModel):
    intent : Intent
    extracted_argument: str 
    media_type: str = "movie"
    discover_params: str = "{}"  

class AgentState(TypedDict):
    user_query: str
    intent: Intent
    extracted_argument: Optional[str]
    media_type: Optional[str]           
    discover_params: Optional[dict]
    local_data: Optional[str]
    live_data: Optional[str]
    final_response: Optional[str]
    year: Optional[str]     # release year the user asked for, e.g. "2026"
    limit: Optional[int]    # how many results the user asked for (default 5)
    outro: Optional[str]    # closing sentence shown under the result list
    person: Optional[dict]  # set when the question is about a person: name, role (director/cast/writer), media filter
    items: Optional[list]   # structured cards for the UI: id, media_type, title, year, overview, poster


