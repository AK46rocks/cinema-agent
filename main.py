from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.api.tmdb_mcp import router as api_router
from app.services.tmdb_client import client as tmdb_http_client

app = FastAPI(title="CinemaVerse Intelligent Agent Engine Backend")

# Allow the React frontend (Vite dev server) to call this API
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3030", "http://127.0.0.1:3030"],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)

# Mount your proxy endpoints under the unified API tree
app.include_router(api_router)

@app.on_event("shutdown")
async def close_http_client():
    await tmdb_http_client.aclose()

@app.get("/health")
def health():
    return {"status": "success", "message": "CinemaVerse Agent"}

#This is optional, but can be added
if __name__ == "__main__":
    import uvicorn
    # Start the local API server on port 8000
    uvicorn.run(app, host="127.0.0.1", port=8000)
