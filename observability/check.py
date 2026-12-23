"""Used by CI, after an agent run: is one trace complete, and do the numbers arrive?"""

import json
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode
from urllib.request import urlopen

EXPECTED = {"agents", "agents-worker", "rag", "gateway"}


def get(url: str, **query: str) -> dict:
    with urlopen(f"{url}?{urlencode(query)}", timeout=10) as response:
        return json.load(response)


now = datetime.now(UTC)
found = get(
    "http://localhost:16686/api/v3/traces",
    **{
        "query.service_name": "agents",
        "query.start_time_min": (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "query.start_time_max": (now + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "query.num_traces": "20",
    },
)
services: dict[str, set[str]] = {}
for group in found["result"]["resourceSpans"]:
    names = {a["key"]: a["value"].get("stringValue") for a in group["resource"]["attributes"]}
    for scope in group["scopeSpans"]:
        for span in scope["spans"]:
            services.setdefault(span["traceId"], set()).add(names["service.name"])
assert any(EXPECTED <= seen for seen in services.values()), services

for query in ('sum(agents_runs_total{status="completed"})', "rag_answer_seconds_count"):
    series = get("http://localhost:9090/api/v1/query", query=query)["data"]["result"]
    assert series and float(series[0]["value"][1]) > 0, (query, series)
print("One trace covers", ", ".join(sorted(EXPECTED)))
