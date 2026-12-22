# Gateway design notes

Each note covers what was chosen, why, and what a larger production system might
do differently.

## One internal format, one adapter per provider

Requests are converted from OpenAI's shape to a small internal format, and each
adapter converts that to its provider's API. Adding a provider means writing one
class, not touching every other one. The cost is that a feature such as tool
calling has to be added to the internal format before any caller can use it.

The adapters use plain `httpx` instead of the providers' SDKs. That keeps
timeouts and retries in one place, which matters because the gateway will do its
own retrying. In production the SDKs would save work tracking API changes.

## Aliases instead of model names

Callers ask for `smart` or `cheap`. Changing model or provider is then a config
edit, not a change to every application. Each alias is an ordered chain, so the
same config drives failover.

Models differ in what they accept. Some reject `temperature`, for example. The
gateway drops such a setting and names it in the `x-gateway-dropped-params`
response header, because failing would tie callers to one provider's rules.

## Unsupported fields are refused

A request with `tools` gets a 400. Ignoring the field would return a normal
looking answer that never calls the tool, which is much harder to debug.

## The first token is awaited before the 200

An HTTP status can't change once it is sent. The gateway waits for the first
token before answering, so a provider that is down gives the caller a real 502.
It can also fail over, because nothing has been sent yet.

After the first token, a failure is sent as an error event inside the stream.
Switching provider at that point would join two different answers together.

## Provider errors are translated

If a provider refuses the gateway's key, the caller sees a 502, not a 401. A 401
would tell callers their own key is wrong. The provider's message is withheld in
that case because it can include part of the key.

If one provider was tried, the caller gets the matching status below. If several
failed, it gets a 502 `all_providers_failed` that lists each reason.

| Provider failure | Gateway response |
|---|---|
| 400, 413, 422 | 400 |
| 401, 403, 404 (bad key or model name) | 502 `provider_misconfigured` |
| 429 | 429, with the provider's `Retry-After` |
| 5xx, connection error, cut-off response | 502 `provider_unavailable` |
| Timeout | 504 `provider_timeout` |

## Disconnected callers stop the provider call

If a caller goes away mid-stream, the gateway closes its connection to the
provider, so it stops waiting on tokens nobody will read.

## Which failures are retried, and which move on

Timeouts, connection errors and 5xx often pass, so they are retried on the same
provider before moving on. The spec says never to retry a 4xx, and the gateway
doesn't. It does separate two kinds:

- **400, 413, 422:** the caller's request is wrong. Every provider would refuse
  it, so the error goes straight back.
- **401, 403, 404, 429 and the rest:** the gateway's key, model name or quota is
  the problem, with this provider only. The next provider can still answer.

The delay before a retry is random between zero and a limit that doubles each
time ("full jitter"). Without the randomness, all the callers that failed
together would retry together and hit a recovering provider at once.

The trade-off is waiting time. In the worst case a request waits for a full
timeout on every attempt. A production system would also set one deadline for the
whole request.

## Circuit breaker

Retries alone make an outage slower, because every request first waits for the
dead provider. After 5 failures in a row the provider is skipped for 30 seconds.
Then one probe request is let through: success closes the circuit, failure
starts another 30 seconds.

- **Why Redis:** all gateway instances share what one of them learns.
- **Why Lua scripts:** Redis runs each script atomically. Otherwise two instances
  could both see that the cool-down has ended and both send the probe.
- **Why Redis's clock:** gateway machines with different clocks still agree on
  when the cool-down ends.
- **If Redis is down,** calls go through as if every circuit were closed. The
  breaker makes failures cheaper, so losing it shouldn't cause one.

Counting consecutive failures is simple but misses a provider that fails half
the time, because each success resets the count. A production system would
usually track the error rate over a sliding window.
