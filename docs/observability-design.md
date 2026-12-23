# Observability design notes

Each note covers what was chosen, why, and what a larger production system might do
differently.

## Metrics, traces and logs answer different questions

A dashboard says *that* answers got slow. A trace says *where* one slow answer spent its
time. The log says what went wrong there. The trace id connects the last two.

## One trace per request, also across a pause

An agent run isn't one request. It is queued, picked up by a worker, stops for a person
and may be resumed hours later by another worker. Passing the trace along in the queue's
message would lose it at that pause. So the run's row in Postgres stores the
`traceparent` of the request that started it, and every worker that touches the run
continues that trace. The wait gets a line of its own, so the trace has no
unexplained gap.

The trade-off: a trace can stay open for days, while many trace stores expect it to end
within minutes. A larger system would start a new trace after a pause and link the two.

## Polling is left out

The UI asks for a run's state every two seconds. Those calls would bury the few that
matter. The UI therefore marks them as "don't record" in the standard `traceparent`
header, and the services follow that without any rules of their own.

## No text in traces

Spans hold names, numbers, times and error messages. Questions, prompts and answers are
left out, because they can contain personal data, and a trace store is open to more
people than a database is. The run's audit trail already has the full text, per user.

## Jaeger, without a separate collector

The spec asks for an OpenTelemetry collector. Jaeger 2 is built on that collector and
receives the standard protocol, so one container of up to 256 MB does both jobs. The
services know only an address, `OTEL_EXPORTER_OTLP_ENDPOINT`. A production system would
put a collector there, to sample and to send traces to a store on disk.

The services always send, also when Jaeger isn't running. The spans are then dropped
without an error in the logs, so that starting Jaeger is the only step to get traces.

## What tracing costs

In the load test at 50 requests a second for 20 seconds, once each way:

| Gateway overhead | p50 | p95 | p99 |
|---|---|---|---|
| Without tracing | 6.1 ms | 7.7 ms | 10.0 ms |
| With tracing | 5.9 ms | 7.7 ms | 21.6 ms |

The usual request pays nothing that can be measured. The slowest 1% may pay for the
moments when a batch of spans is packed and sent in the same process, but one short run
each isn't enough to be sure.

## The worker shares its numbers through files

Runs happen in processes that Celery forks, and Prometheus asks one address. The Python
client's multiprocess mode solves this: each process writes its numbers to a file, and
the worker's main process adds them up. The files are in memory and start empty with
each container.

Another way is to calculate the numbers from Postgres. It would survive restarts, but a
failed run that succeeds on its next try would make a counter go down, which Prometheus
reads as a restart.

## Spend comes from the database

Counters start at zero when the gateway restarts. That is fine for rates, but a budget
chart must not forget what was spent. So the gateway reads the month's and the day's
spend from `usage_logs` each time Prometheus asks, which is every 5 seconds. With many
teams or millions of rows, a table of daily totals would be better.

## Counters start at zero on purpose

Prometheus sees a rise only between two values. A counter that first appears as 1 never
counts that first event, which matters with ten runs a day. Where the possible labels
are known, the services create them at zero when they start.
