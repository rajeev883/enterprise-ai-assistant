# Gateway design notes

Each note covers what was chosen, why, and what a larger production system might
do differently.

## One internal format, one adapter per provider

Requests are converted from OpenAI's shape to a small internal format, and each
adapter converts that to its provider's API. Adding a provider means writing one
class, not touching every other one. The cost is that a feature such as tool
calling had to be added to the internal format before any caller could use it.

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

A request with `response_format`, for example, gets a 400. Ignoring the field
would return a normal looking answer in the wrong format, which is much harder to
debug.

## Tool calling

The three APIs describe the same thing differently. OpenAI sends arguments as a
string of JSON, Anthropic and Ollama as an object. Anthropic wants all results of
one turn in a single user message, and OpenAI wants one message each. The
adapters hide that, so a caller always sees OpenAI's shape.

- **Streams send each tool call whole.** Half of a call's arguments can't be run,
  so the adapters join the pieces. Text still arrives token by token.
- **A tool can't be forced.** Claude Opus 5.6 refuses it, so an alias that may lead
  to that model can't promise it. `tool_choice` takes `auto` and `none`.
- **Models that can't use tools are skipped.** `supports_tools: false` in
  `models.yaml` marks them. OpenAI's Chat Completions API takes tools only with
  reasoning off, which `gpt-6.2-sol` doesn't allow.
- **Gemini's signatures are carried along.** Gemini signs its tool calls and refuses
  a conversation in which the signature is missing. The gateway returns it in
  `extra_content` and callers send it back unchanged. After a failover the calls
  came from another model, so the gateway adds the stand-in value that Google
  documents for this.
- **A garbled tool call is retried.** Groq reports one as a 400, although the
  request was fine. The gateway treats it as a provider failure.

## One adapter, eight compatible providers

Gemini, Groq, Amazon Bedrock, Cloudflare, OpenRouter, NVIDIA, Cerebras and Mistral all copy OpenAI's API,
each with small differences. Those are settings in `models.yaml`, not subclasses:
Cloudflare stops at 256 tokens unless told otherwise and refuses `null` as a message's
text, and Mistral wants tool call ids of 9 characters, also for calls that another
provider made before a failover. A new compatible provider is then usually only a few
lines of YAML.

Free tiers differ in what they allow. NVIDIA's trial terms rule out production use, so
the server's setup script doesn't ask for that key.

Amazon Bedrock is paid per token, but from credit that the AWS account already has. It has no
daily number of requests, so it comes before the free plans, and they back it up when the
credit ends. Its key lasts 180 days and can only ask models. Short-lived AWS credentials from
the server's own role would be safer. They need signed requests, which this adapter doesn't do.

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
| 401, 402, 403, 404 (bad key, no credit or wrong model name) | 502 `provider_misconfigured` |
| 429 | 429, with the provider's `Retry-After` |
| 5xx, connection error, cut-off response | 502 `provider_unavailable` |
| Timeout | 504 `provider_timeout` |

## Disconnected callers stop the provider call

If a caller goes away mid-stream, the gateway closes its connection to the
provider, so it stops waiting on tokens nobody will read.

## Which failures are retried, and which move on

Connection errors and 5xx often pass, so they are retried on the same provider
before moving on. A timeout moves on at once, unless no other provider is left:
the person has already waited, and a second try can take just as long. The spec
says never to retry a 4xx, and the gateway doesn't. It does separate two kinds:

- **400, 413, 422:** the caller's request is wrong. Every provider would refuse
  it, so the error goes straight back.
- **401, 402, 403, 404, 429 and the rest:** the gateway's key, credit, model name
  or quota is the problem, with this provider only. The next provider can still
  answer.

Groq sends a 413 when one request needs more tokens than the account may use per
minute (8,000 on its free tier). That is a quota, so the adapter treats it as a
429 and the next provider gets the request.

Anthropic reports an account without credit as a 400, so its adapter recognises
that message and treats it as a 402.

The delay before a retry is random between zero and a limit that doubles each
time ("full jitter"). Without the randomness, all the callers that failed
together would retry together and hit a recovering provider at once.

Waiting time is limited per provider: 30 seconds for Gemini, Groq and Bedrock, 90 for
OpenAI's and Anthropic's larger models, and 120 for a local model. At first every
provider had 120 seconds and timeouts were retried. A Gemini that didn't answer
then held a question for 4 minutes before Groq got it, but document search stops
waiting after 3, so nobody saw Groq's answer.

Once a request is 75 seconds old, no other try or provider is started. Without that
limit, every provider added to a chain would add its own wait.

The trade-off is that a slow but good answer is cut off and paid for twice.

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

## API keys are stored as SHA-256 hashes

A leaked database then doesn't leak working keys. Passwords need a slow hash such
as bcrypt because people choose guessable ones. These keys are 256 random bits,
so guessing is hopeless and a fast hash keeps each request cheap.

The key is looked up in Postgres on every request, so revoking one works at once.
At higher traffic the lookup would be cached for a few seconds, trading a short
delay in revocation for fewer queries.

## Budgets are checked before, and charged after

The cost isn't known until the answer ends, so the check compares what has been
spent so far with the budget. Requests already running can take a team slightly
over. A strict limit would reserve the maximum possible cost up front, and would
refuse many requests that would have fitted.

Spend is summed from the usage log each time, so there is one source of truth
and nothing to drift apart. An index covers the query. With millions of rows a
month, a running total per team would replace it.

If an answer is cut short, the provider still bills for it but sends no token
count. The gateway estimates one, at four characters per token. Otherwise a
caller could dodge its budget by disconnecting just before the end.

## Token bucket, not a fixed window

A fixed window of 60 requests per minute allows 120 in two seconds, half on each
side of the minute mark. A bucket refills continuously, so it allows a burst up
to its size and then holds the average rate.

- **Atomic across instances:** reading the level and taking from it happen in one
  Lua script in Redis. Done as two steps, two instances could both read "1 left"
  and both go ahead.
- **Tokens per minute:** the count isn't known up front, so the prompt's estimate
  is taken first and corrected afterwards. The bucket may go below zero, and the
  team then waits until it has refilled.

## Saved answers: exact match only

People ask the same things. For a repeated question, the slowest and only paid step is the
model, so the gateway keeps answers in Redis for an hour and gives them again. A hit takes
milliseconds instead of seconds and costs nothing.

The key is a SHA-256 hash of everything that shapes the answer: messages, `max_tokens`,
`top_p`, `stop`, the alias, and the model behind it with its options. Changing the model in
`models.yaml` therefore starts afresh.

- **Why not by similar meaning?** A semantic cache compares embeddings and gets more hits.
  But "limit for hotels in Pune" and "in Paris" are very similar and have different
  answers. A wrong hit is a wrong answer that looks right.
- **Temperature 0 only.** A higher one, or none, asks for variety.
- **No tools.** A tool call is a step in a live task. The agents send `no-store` for all their
  steps too, because a step that failed must not get the same reply again. So do the evals,
  which measure the model.
- **Only complete answers from the first choice.** A backup may be a weaker model, and its
  answer would outlive the outage. The price is that repeats aren't saved during one.
- **Each team has its own.** With a shared cache, a fast reply would reveal what another
  team had asked.
- **Not for `private-*`.** Its users were told that their questions and answers aren't
  saved. So guests' repeated questions still cost money.

### Streams are saved too

The chat streams its answers, so leaving streams out would miss most repeats. The gateway
collects the text while passing it on and saves it only after a proper end. A hit is sent in
one piece, since imitating typing would only add waiting. Streamed and whole requests share
the same saved answer.

### What a hit costs

A hit passes the same checks as any request. It takes one request from the rate limit, because
the gateway still does work. Its estimated tokens are given back and its cost is $0, because no
provider was paid. A team without budget gets a 402 even if an answer is saved. Serving it
would be free, but "over budget" would then sometimes work and sometimes not.

Hits are in `usage_logs` with the provider `cache`, 0 tokens and $0, so budgets stay exact
and the status page counts them. `gateway_cache_lookups_total` gives the hit rate, and
`gateway_cache_saved_usd_total` the money saved.

### Can a saved answer be out of date?

The usual danger is small here. Document search puts the passages it found into the prompt,
so a changed passage changes the key, and the old answer is never found again. What remains
is anything outside the prompt, and a poor answer that repeats for up to an hour.
`no-cache` asks for a new one. A longer time would give more hits and keep mistakes longer.

### What a larger system would add

Two identical requests at the same moment both go to the provider. A short lock in Redis
would let the second wait for the first. The cache also shares its Redis with rate limits
and the agents' queue. Answers over 20,000 characters aren't saved and all of them
expire, but at high traffic it should have its own Redis that drops the least used answers.

## What happens when a datastore is down

| Down | Effect | Why |
|---|---|---|
| Redis | Requests continue without rate limits, the circuit breaker or saved answers | Budgets still cap the cost, so staying up is worth more |
| Postgres | Requests get a 503 | Nobody can be authenticated or billed |

## What is logged

Every request that passes the key, budget and rate checks gets a row in
`usage_logs`, including ones that fail. Refused requests don't. Writing a row for
each would let a runaway client load the database that the limits protect. They
are counted in the Prometheus metrics instead.

## Metrics and the usage log do different jobs

The usage log in Postgres is exact and is what budgets rely on. Prometheus
metrics are cheap to query over time and drive the dashboard, but they reset when
the gateway restarts, so nothing is billed from them.

Metrics are labelled by team, provider and status, never by API key or request.
Each distinct label value creates a new time series, and unbounded ones are a
common way to overload Prometheus.

The overhead metric leaves out the time spent waiting for providers, including
the delays between retries. Total
latency mostly shows how slow the model is. Overhead shows whether the gateway
itself is the problem.

Tracing is described in [observability-design.md](observability-design.md).
