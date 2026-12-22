"""Compare the team of agents with a single agent on the same tasks.

python -m eval.run              run what hasn't been run yet, then print the table
python -m eval.run --only one-fact preference
python -m eval.run --report     only print the table

Emails and tickets are mocks in memory, and every action is approved at once. The
document search and the model are real. Each result is saved as soon as it is there,
so after a daily limit the next start carries on where this one stopped.
"""

import argparse
import asyncio
import json
import os
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import yaml
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.audit import MemoryRecorder
from app.config import Settings
from app.gateway import Gateway, GatewayError
from app.graph import Context, Team, build_graph
from app.memory import MemoryPreferences
from app.run import LimitReached, Run
from app.services import NoNotes, build_team
from app.tools.base import Tool
from eval.baseline import single_agent
from eval.checks import failures, new_office

HERE = Path(__file__).parent
SYSTEMS = ("multi", "single")
RESULTS = "results.jsonl"
I_DONT_KNOW = "I don't know. Go on with what you have found."


class ApprovedRun(Run):
    """The single agent has no approval step, so its actions run at once here."""

    async def use(self, agent: str, tool: Tool[Any], arguments: str) -> dict[str, Any]:
        result = await super().use(agent, tool, arguments)
        if "needs_approval" in result:
            return await self.perform(tool, result["needs_approval"])
        return result


class SavedSearches(httpx.AsyncBaseTransport):
    """Answers a question that was asked before from a file. Both systems then see the
    same documents, and a repeated question costs no model calls."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._saved = json.loads(path.read_text("utf-8")) if path.exists() else {}
        self._real = httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        question = json.loads(await request.aread())["question"].strip().lower()
        if question not in self._saved:
            response = await self._real.handle_async_request(request)
            await response.aread()
            if response.status_code != 200:
                return response
            self._saved[question] = response.json()
            self._path.write_text(json.dumps(self._saved, indent=1), "utf-8")
        return httpx.Response(200, json=self._saved[question])


async def team_of_agents(run: Run, team: Team) -> dict[str, Any]:
    graph = build_graph(InMemorySaver())
    config: Any = {"configurable": {"thread_id": "eval"}, "recursion_limit": 100}
    work: Any = {"turns": 0}
    while True:
        await graph.ainvoke(work, config, context=Context(run, team))
        state = await graph.aget_state(config)
        if not state.interrupts:
            output: dict[str, Any] = state.values["output"]
            return output
        pending = state.interrupts[0].value
        note = I_DONT_KNOW if pending["action"] == "ask_human" else ""
        decision = {"status": "approved", "args": pending["args"], "note": note}
        work = Command(resume=decision | {"approval_id": "eval", "by": "eval"})


async def run_task(
    system: str, task: dict[str, Any], settings: Settings, folder: Path
) -> dict[str, Any]:
    office = new_office()
    recorder = MemoryRecorder()
    preferences = MemoryPreferences({"demo": task.get("preferences", {})})
    started = time.monotonic()
    async with (
        httpx.AsyncClient(timeout=settings.timeout_seconds) as client,
        httpx.AsyncClient(
            timeout=settings.timeout_seconds, transport=SavedSearches(folder / "searches.json")
        ) as search_client,
    ):
        model = Gateway(
            client,
            settings.gateway_url,
            settings.gateway_api_key,
            settings.agent_model,
            settings.patience_seconds,
        )
        team = build_team(search_client, settings, office, preferences, NoNotes())
        kind, go = (Run, team_of_agents) if system == "multi" else (ApprovedRun, single_agent)
        run = kind(task["request"], model, recorder, settings.limits)
        try:
            output = await go(run, team)
            problems = failures(task, output, office)
        except LimitReached as exc:
            output, problems = {"answer": ""}, [str(exc)]
    # Saving preferences isn't part of the task, and the single agent doesn't do it.
    counted = [step for step in recorder.steps if step.agent != "memory"]
    used = [step.payload["tool"] for step in counted if step.type == "tool"]
    return {
        "system": system,
        "task": task["id"],
        "ok": not problems,
        "problems": problems,
        "model": next((s.payload["model"] for s in counted if s.type == "model"), ""),
        "model_calls": sum(step.type == "model" for step in counted),
        "tool_calls": len(used),
        "searches": used.count("rag_search"),
        "tokens": sum(step.tokens for step in counted),
        "cost_usd": str(sum((step.cost_usd for step in counted), Decimal(0))),
        "seconds": round(time.monotonic() - started, 1),
        "answer": output["answer"],
        "emails": office.sent,
        # What each agent did, to see why a task failed.
        "trail": [
            [step.agent, step.payload["tool"], step.payload.get("arguments", "approved")]
            for step in counted
            if step.type == "tool"
        ],
    }


def report(results: list[dict[str, Any]]) -> str:
    lines = [
        "| System | Tasks done | Model calls | Tool calls | Tokens | Cost per task |",
        "|---|---|---|---|---|---|",
    ]
    for system, name in (("multi", "Team of agents"), ("single", "Single agent")):
        rows = [result for result in results if result["system"] == system]
        if not rows:
            continue
        done = sum(row["ok"] for row in rows)

        def mean(key: str, rows: list[dict[str, Any]] = rows) -> float:
            return sum(float(row[key]) for row in rows) / len(rows)

        lines.append(
            f"| {name} | {done} of {len(rows)} | {mean('model_calls'):.1f} | "
            f"{mean('tool_calls'):.1f} | {mean('tokens'):,.0f} | ${mean('cost_usd'):.5f} |"
        )
    by_task: dict[str, dict[str, Any]] = {}
    for result in results:
        by_task.setdefault(result["task"], {})[result["system"]] = result
    lines += ["", "| Task | Team | Single |", "|---|---|---|"]
    for task, pair in by_task.items():
        cells = [
            "" if s not in pair else "done" if pair[s]["ok"] else "; ".join(pair[s]["problems"])
            for s in SYSTEMS
        ]
        lines.append(f"| {task} | {cells[0]} | {cells[1]} |".replace("\n", " "))
    return "\n".join(lines)


async def run_missing(only: list[str], folder: Path, results: list[dict[str, Any]]) -> str | None:
    """Add what is missing to the results. Returns why it had to stop early, if it did."""
    settings = Settings.from_env(os.environ)
    done = {(result["system"], result["task"]) for result in results}
    for task in yaml.safe_load((HERE / "tasks.yaml").read_text("utf-8")):
        if only and task["id"] not in only:
            continue
        for system in SYSTEMS:
            if (system, task["id"]) in done:
                continue
            try:
                result = await run_task(system, task, settings, folder)
            except GatewayError as exc:
                return f"Stopped at {task['id']}: {exc}"
            results.append(result)
            with (folder / RESULTS).open("a", encoding="utf-8") as file:
                file.write(json.dumps(result) + "\n")
            outcome = "ok" if result["ok"] else "; ".join(result["problems"])
            print(f"{task['id']:<24}{system:<8}{result['seconds']:>6.0f} s  {outcome}", flush=True)
    return None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", nargs="+", default=[], help="task ids")
    parser.add_argument("--report", action="store_true")
    parser.add_argument("--folder", type=Path, default=Path("data/eval"))
    options = parser.parse_args()
    folder: Path = options.folder
    folder.mkdir(parents=True, exist_ok=True)
    saved = (folder / RESULTS).read_text("utf-8") if (folder / RESULTS).exists() else ""
    results = [json.loads(line) for line in saved.splitlines()]
    stopped = None
    if not options.report:
        stopped = asyncio.run(run_missing(options.only, folder, results))
    print("\n" + report(results))
    if stopped:
        print(f"\n{stopped}\nRun this again to carry on.")
    return 1 if stopped else 0


if __name__ == "__main__":
    raise SystemExit(main())
