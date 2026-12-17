<<<<<<< Updated upstream
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from graph import cinema_agent

app = FastAPI(title="Cinema Agent")

# Allow the React frontend (Vite dev server) to call this API
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3030", "http://127.0.0.1:3030"],
    allow_methods=["POST", "GET"],
    allow_headers=["*"],
)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=500)


class ChatResponse(BaseModel):
    reply: str


@app.get("/")
def root():
    return {"status": "ok"}


# Plain `def` so FastAPI runs the blocking LangGraph/Gemini calls in a threadpool
@app.post("/chat", response_model=ChatResponse)
def chat(body: ChatRequest):
    try:
        result = cinema_agent.invoke({"user_query": body.message.strip()})
    except Exception as e:
        print("cinema_agent error:", e)
        raise HTTPException(status_code=500, detail="Cinema agent failed")
    return {"reply": result.get("final_response") or "Sorry, I couldn't come up with an answer."}
=======
# main.py
from fastapi import FastAPI
from app.api.tmdb_mcp import router as api_router

app = FastAPI(title="CinemaVerse Intelligent Agent Engine Backend")

# Mount your proxy endpoints under the unified API tree
app.include_router(api_router)

@app.get("/health")
def health():
    return {"status":"sucess", "message": "CinemaVerse Agent"}

#This is optional, but can be added
if __name__ == "__main__":
    import uvicorn
    # Start the local API server on port 8000
    uvicorn.run(app, host="127.0.0.1", port=8000)
>>>>>>> Stashed changes
