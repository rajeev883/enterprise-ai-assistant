"""A stand-in for a model server, in Ollama's format, so the whole system can run
without a key: `python tests/fake_model.py [port]`.

It reads what the agents and the document search ask, and gives the reply that a
sensible model would. Everything around the model is real.
"""

import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

# Seconds per word of a stream and per other reply, to see the UI while it waits.
WORD_DELAY = float(os.environ.get("WORD_DELAY", "0"))
REPLY_DELAY = float(os.environ.get("REPLY_DELAY", "0"))

ANSWER = "Hotels cost at most $300 a night, tax included [1]. Breakfast is always free [1]."
EMAIL = {
    "subject": "Your refused hotel expense",
    "body": "Hi Dana,\n\nYour claim was refused because hotels are limited to $300 a night, "
    "and yours was $420.\n\nBest regards",
}


def reply(messages: list[dict[str, Any]], tools: set[str]) -> str | tuple[str, dict[str, Any]]:
    """Text, or a tool to call with its arguments."""
    asked = messages[1]["content"]
    if not tools:
        if "Claims:" in asked:
            claims = asked.split("Claims:")[1].strip().splitlines()
            return "\n".join(
                f"{n}: {'UNSUPPORTED' if 'Breakfast' in claim else 'SUPPORTED'}"
                for n, claim in enumerate(claims, start=1)
            )
        return ANSWER
    if "finish" in tools:
        return _supervise(asked)
    if "submit_review" in tools:
        return "submit_review", {"approved": True}
    if "draft_email" in tools:
        return "draft_email", EMAIL
    if "send_email" in tools:
        return "send_email", {"to": "dana@example.com"}
    if "save_preference" in tools:
        wants_short = "short" in asked.split("The employee wrote:")[1]
        return (
            ("save_preference", {"key": "reply_length", "value": "short"})
            if wants_short
            else "Nothing"
        )
    used = sum(message["role"] == "tool" for message in messages)
    if used == 0:
        return "ticket_lookup", {"ticket_id": 1001}
    if used == 1:
        return "rag_search", {"question": "What is the price limit for hotels?"}
    return "Dana's $420 hotel night was refused. The limit is $300 a night [1]."


def _supervise(situation: str) -> tuple[str, dict[str, Any]]:
    if "Findings:" not in situation:
        return "research", {"questions": ["What does ticket 1001 say?", "What is the hotel limit?"]}
    if "send" not in situation.partition("Findings:")[0]:
        return "finish", {"answer": "The limit is $300 a night [1]."}
    if "Draft, approved" not in situation:
        return "write", {"instructions": "Explain to Dana why the claim was refused"}
    if "Actions already taken:" not in situation:
        return "act", {"instructions": "Send the draft to dana@example.com"}
    return "finish", {"answer": "I sent Dana an email that explains the $300 limit [1]."}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        tools = {tool["function"]["name"] for tool in body.get("tools", [])}
        answer = reply(body["messages"], tools)
        time.sleep(REPLY_DELAY)
        self.send_response(200)
        self.end_headers()
        end = {"done": True, "done_reason": "stop", "prompt_eval_count": 100, "eval_count": 20}
        if not isinstance(answer, str):
            call = {"function": {"name": answer[0], "arguments": answer[1]}}
            self._send({"message": {"content": "", "tool_calls": [call]}} | end)
        elif body["stream"]:
            for word in answer.split(" "):
                self._send({"message": {"content": word + " "}})
                time.sleep(WORD_DELAY)
            self._send({"message": {"content": ""}} | end)
        else:
            self._send({"message": {"content": answer}} | end)

    def _send(self, value: dict[str, Any]) -> None:
        self.wfile.write(json.dumps(value).encode() + b"\n")
        self.wfile.flush()

    def log_message(self, format: str, *args: Any) -> None:
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 11434
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
