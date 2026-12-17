# from fastapi import FastAPI

# from app.routes.agent import router as agent_router

# app = FastAPI(title="HRMS AI Agent", version="0.1.0")

# app.include_router(agent_router, prefix="/agent", tags=["agent"])


# @app.get("/health")
# def health():
#     return {"status": "ok"}

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse

from app.routes.agent import router as agent_router

app = FastAPI(title="HRMS AI Agent", version="1.0.0")

app.include_router(agent_router, prefix="/agent", tags=["agent"])

BASE_DIR = Path(__file__).resolve().parent.parent
UI_FILE = BASE_DIR / "static" / "index.html"


@app.get("/health")
def health():
    return {
        "status": "healthy",
        "service": app.title,   # "HRMS AI Agent"
        "version": app.version, # "1.0.0"
    }


# @app.get("/")
# def test_ui():
#     return FileResponse(UI_FILE)