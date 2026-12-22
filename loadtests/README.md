# Gateway load test

Measures the gateway's latency, the time it adds to each request, and what
happens when the main provider dies. It runs in its own Docker stack with two
mock providers that answer after 200 ms, so it costs nothing and doesn't touch
your teams or usage data. You need Docker only.

From the repository's main folder:

```
docker compose -f loadtests/docker-compose.yml up -d --build --wait
docker compose -f loadtests/docker-compose.yml run --rm k6
docker compose -f loadtests/docker-compose.yml run --rm -e KILL_PRIMARY_AT=20 k6
```

The second command is a steady run of 50 requests a second for 60 seconds. The
third does the same and crashes the main provider after 20 seconds. Watch it live
on the dashboard at <http://localhost:3001>. To repeat the failover run, start
the crashed provider again with the first command.

`-e RATE=100` and `-e DURATION=30` change the load. Stop everything with:

```
docker compose -f loadtests/docker-compose.yml down -v
```

## Results

Measured on 22 December 2026 with one gateway instance. The gateway, providers,
databases and load generator shared one 4-core cloud machine (Intel Xeon,
2.3 GHz), so treat the numbers as a guide and run it on your own machine.

### Steady load: 50 requests a second for 60 seconds

All 3,001 requests succeeded.

| Milliseconds | p50 | p95 | p99 | Max |
|---|---|---|---|---|
| Total latency | 207.8 | 211.3 | 214.2 | 232.9 |
| Gateway overhead | 5.3 | 8.0 | 10.6 | 23.7 |

Overhead is the total latency minus the time spent waiting for the provider. It
includes the key check, budget check, rate limit and usage log.

### Main provider killed after 20 seconds

All 3,001 requests succeeded: 990 from the main provider and 2,011 from the
backup.

| Milliseconds | p50 | p95 | p99 | Max |
|---|---|---|---|---|
| Total latency | 207.6 | 211.4 | 216.2 | 791.5 |
| Gateway overhead | 5.2 | 8.2 | 11.7 | 421.6 |

Only the few requests caught by the crash were slow, because they waited for a
retry. After that the circuit breaker sent everything straight to the backup. In
two of three failover runs the slowest request took 5.3 seconds, because it
waited out the gateway's 5-second limit for connecting to the dead provider.

![The dashboard during a steady run and then a failover run](../docs/images/gateway-dashboard.png)

### Finding the limit

| Requests a second | Overhead p50 | Overhead p95 |
|---|---|---|
| 100 | 5 ms | 96 ms |
| 130 | 5 ms | 52 ms |
| 160 | 58 ms | 953 ms |
| 250 | 128 ms | 1,522 ms |

These were single 12-second runs, so they vary: 100 came out slower than 130. One
instance is comfortable up to about 130 requests a second here. Past that its
single CPU core is full and requests queue. More instances can share the load,
because all shared state is in Postgres and Redis.

The first version failed this test. At 100 requests a second it sometimes slowed
to several seconds per request. Profiling it at 250 showed two thirds of the CPU
time going into the HTTP client, which checked hundreds of idle connections on
every request. Keeping at most 20 idle ones fixed it. The same runs showed that
bursts used up the Redis connections and skipped rate limits, which is fixed too.
