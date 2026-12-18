import os
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.api.tmdb_mcp import router as api_router
from app.services.tmdb_client import client as tmdb_http_client

app = FastAPI(title="CinemaVerse Intelligent Agent Engine Backend")

# Origins allowed to call this API. Set ALLOWED_ORIGINS="https://your-site.web.app,https://your-site.firebaseapp.com"
# (comma separated) in production; local dev origins are always allowed.
ALLOWED_ORIGINS = ["http://localhost:3030", "http://127.0.0.1:3030"] + [
    o.strip().rstrip("/") for o in os.getenv("ALLOWED_ORIGINS", "").split(",") if o.strip()
]

# Allow the React frontend to call this API
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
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
