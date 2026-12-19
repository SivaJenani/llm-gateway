"""Ollama-compatible local responder for the isolated outage drill."""

from fastapi import FastAPI

app = FastAPI()


@app.post("/api/chat")
async def respond():
    return {
        "model": "drill-model",
        "message": {"content": "OK"},
        "prompt_eval_count": 5,
        "eval_count": 1,
    }
