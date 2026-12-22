"""A stand-in LLM provider: answers in OpenAI's format after a fixed delay.

POST /crash kills the process, which is how the load test takes a provider down.
"""

import asyncio
import os

from fastapi import FastAPI

LATENCY_SECONDS = float(os.environ.get("LATENCY_SECONDS", "0.2"))

app = FastAPI()


@app.post("/chat/completions")
async def chat() -> dict[str, object]:
    await asyncio.sleep(LATENCY_SECONDS)
    return {
        "choices": [{"message": {"content": "A mock answer."}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 50},
    }


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/crash")
async def crash() -> None:
    os._exit(1)
