# Observability

Prometheus collects the gateway's metrics every 5 seconds and Grafana draws them.

```
docker compose --profile gateway --profile observability up -d --build --wait
```

Open <http://localhost:3000>. The **LLM gateway** dashboard is there without a
login. To change it, sign in as `admin` with `GRAFANA_ADMIN_PASSWORD` from `.env`
(`admin` if unset). To keep a change, export the dashboard as JSON over
`grafana/dashboards/gateway.json`.

The raw metrics are at <http://localhost:8000/metrics>. They include team names
and spend, so a public deployment must not expose that path.
