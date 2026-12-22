"""Run one request from the command line and print each step.

python -m app.cli "How early do I have to book an international flight?"
"""

import asyncio
import os
import sys
from decimal import Decimal

import httpx

from app.audit import MemoryRecorder, Step
from app.config import Settings
from app.gateway import Gateway, GatewayError
from app.run import LimitReached, Run
from app.supervisor import supervise
from app.tools.rag_search import rag_search


class PrintingRecorder(MemoryRecorder):
    async def add(self, step: Step) -> None:
        await super().add(step)
        if step.type == "tool":
            print(f"  {step.agent} used {step.payload['tool']}: {step.payload['arguments']}")
        elif step.type == "model":
            print(f"  {step.agent} asked {step.payload['model']} ({step.tokens} tokens)")


async def main(request: str) -> int:
    settings = Settings.from_env(os.environ)
    recorder = PrintingRecorder()
    async with httpx.AsyncClient(timeout=httpx.Timeout(300, connect=5)) as client:
        model = Gateway(
            client,
            settings.gateway_url,
            settings.gateway_api_key,
            settings.agent_model,
            settings.patience_seconds,
        )
        run = Run(request, model, recorder, settings.limits)
        tools = [rag_search(client, settings.rag_url, settings.patience_seconds)]
        try:
            answer = await supervise(run, tools)
        except (GatewayError, LimitReached) as exc:
            print(f"\nStopped: {exc}")
            return 1
    print(f"\n{answer}\n")
    for number, source in enumerate(run.sources, start=1):
        print(f"[{number}] {source['title']} > {source['section']} ({source['source']})")
    cost = sum((step.cost_usd for step in recorder.steps), Decimal(0))
    print(f"\n{len(recorder.steps)} steps, {run.tokens} tokens, ${cost:.4f} without search")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    sys.exit(asyncio.run(main(sys.argv[1])))
