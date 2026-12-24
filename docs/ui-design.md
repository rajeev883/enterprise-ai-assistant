# UI design notes

Each note covers what was chosen, why, and what a larger production system might do
differently.

## Streamlit, and what it costs

The whole UI is Python, with no separate frontend to build. The price is that Streamlit
runs a page's script again on every click, and keeps the state on the server. For a
demo with a few users that is fine. A product with many users would get a React frontend
on the same APIs, which is why all logic lives in the services.

## One look, mostly from the theme

Colours, type and sizes are settings in `ui/.streamlit/config.toml`, for a light and a dark
version. The page follows the visitor's own setting. `ui/assets/style.css` holds only what the
theme can't do, such as the speech bubble around a question. It relies on Streamlit's internal
names, which can change, so it is kept short and the Streamlit version is pinned.

Yellow means one thing: a source stands behind this. It marks the numbers in an answer that lead
to a passage, and only those that really have one below. The front page uses it the same way.

The font comes from the site itself. Loading it from Google would send every visitor's address
there before they agreed to anything.

## The live answer is a draft

Document search removes sentences that their source doesn't support, and it can only do
that once the answer is complete. Streaming the answer therefore means showing text that
nobody has checked yet. Waiting in silence for ten seconds or more is worse, so the draft
is shown under the word "Draft", and the checked answer takes its place. What was removed
stays visible in a list of its own.

`POST /ask/stream` sends one JSON object per line. Its last line is exactly what
`POST /ask` returns, so there is one way to check an answer, not two. Errors also come as
a line, because the status code is sent before the model has answered.

## Two kinds of request, chosen by the person

A question takes two model calls and a task about ten or more. A model could decide which
of the two is meant, but that is another call that can go wrong, and free plans allow
100 a day. A switch above the message box is cheaper and shows what is going to happen.

## Progress by polling

While a task runs, the page asks for its state every two seconds. Only that part of the
page is drawn again, and polling stops as soon as a decision is needed, so nothing
disturbs a person who is editing an email. A push connection would save requests, but at
one user there is nothing to save.

The state is in Postgres, not in the browser. So a task that waits for approval is still
there after a reload or a restart.

## The approval card shows plain text

A person approves what they see, so they must see all of it. The email is shown without
any formatting, because Markdown could hide a link's address or drop a part. An edit goes
through the same checks as the original, in the agent service. The UI can't get around
the list of allowed recipients.

## Text from models and documents is untrusted

An answer that contains a Markdown image makes the browser load it, without a click. A
document with hidden instructions could use the image's address to carry data out.
`app/text.py` removes images and links from answers and passages. It also escapes dollar
signs: otherwise "$300 to $420" turns into a formula.

## The admin key is typed in

The UI could read the key from its settings, which saves some typing. But then a mistake
in the login would be enough to change budgets. The key is kept for one browser session, on
the server. With a login, only the addresses in `ADMIN_EMAILS` get the page at all.

A budget of $0 needs an extra tick, because it blocks a team completely and is easy to
set by accident. A new key stays on the screen until the person says it is saved, because
the gateway keeps only its hash.

## Errors say what to do

"429" and "connection refused" help nobody who just wants an answer. `explain` in
`app/services.py` turns the known failures into a sentence and a next step, such as the
command that starts a missing service. The original message is one click away.

## Sign in with Google

Own passwords need hashing, resets and protection against guessing, and a leak hurts people
on other sites too. Google does all of that for free, and Streamlit supports it. The price
is that everyone needs a Google account. A company would point the same code at its own
OpenID Connect provider with `OIDC_METADATA_URL`.

`ALLOWED_EMAILS` is empty at first, so a new site is closed until somebody opens it. The list
is checked on every page and every call to the agents, not only at the login, because
Streamlit's cookie lasts 30 days. An address counts only if Google has verified it.

Data is stored under Google's id for the account, not the address. An address can pass to
another person, and the id also keeps addresses out of the tickets that all users can read.

## Guests, and how well a limit can hold

A recruiter won't ask for an invitation just to try a demo. So a guest can ask a few questions
without an account. Tasks need a login, because each takes about ten AI requests.

Without an account, no limit per person is exact. A cookie or a session is new after a click. The
network address is harder to change, so it is what counts. It is wrong both ways: an office may
share one address, and a phone that leaves the Wi-Fi gets another. IPv6 is counted by /64
network, because one device has many addresses in it. The real protection is the second limit,
for all guests together. It keeps guests from using up the free plan's requests.

Caddy writes the visitor's address at the end of `X-Forwarded-For`. Only that last entry is
read, because a visitor can send the header with anything in it.

The counters are in Redis. One script checks and raises both, so two questions at the same
moment can't both be the last one. The key is a hash of the address made with a secret, because
a plain hash of an address can be undone by trying all of them. It expires after 24 hours. If
Redis is down, guests have to wait: the gateway lets requests through in that case because its
budgets still apply, but here nothing else would stop them.

Guests' questions go only to AI providers that don't train on them. That is fairer to somebody
who just clicks a button. It is also needed: Google's terms don't allow the free Gemini plan for
apps offered to people in the EU, Switzerland or the UK.

## The agent service checks for itself

It used to believe a header with the user's name, so whoever could reach it could be anyone.
Now the UI signs a token that names the user and is valid for a minute. Google's own token
would not do: it runs out after an hour, while the login goes on. Both services share one
secret, which is simple, but means that the agent service could make tokens too. A larger
system would sign with a private key that only the login service has.

Document search takes a token of its own kind for people's own PDFs. The shared documents need
none, because all users see the same ones. It has no public port.

## Without a login, only this computer

The project should start without a Google account. The danger is putting that setup online by
accident, so without a login the UI only answers when it is opened as `localhost`. One Google
setting without the others also keeps it closed. This reads the `Host` header, which a caller
can fake if the port itself is public, so Docker Compose still binds it to `127.0.0.1`.

## A status page instead of a public Grafana

The site's owner wants to see traffic, cost and failures on the public site too. Opening Grafana
to the internet would show the system's internals and add a second login to protect. The Status
page shows only the few numbers that matter, behind the login that is already there.

The numbers come from the gateway's usage log, not from Prometheus. The log is exact, it is there
without the monitoring containers, and a restart doesn't reset it. Medians are used, not
averages, because one slow request would hide how fast the others were.

`GET /status` needs no key, like `/metrics`, and names no team. Neither has a public
port. A larger system would give the services identities of their own, so that being on the
internal network isn't enough.

## Live charts, without opening Grafana

The Admin page draws a few charts itself. The UI's server asks Prometheus over the internal
network, with queries that are fixed in the code, so nothing new is open to the internet.
Putting Grafana behind a proxy with the Google login would show more, but one mistake there
would open every dashboard. For the full dashboards there are links that work through SSH.

Prometheus estimates counts between its samples. That is good enough to see what is happening
now. The Status page reads the exact log.

## Every answer shows its work

People trust an answer more if they can check it. The section under each answer lists what the
search found, which model wrote the draft, which one checked it, and what that took. It is
closed at first, because most people only want the answer.

The record is made where the calls happen, not read back from the traces: traces are optional
and only the operator sees them.

## Thumbs without names

A thumb down is only useful with the question and the answer, so both are stored, and a line
beside the thumbs says so. Who clicked isn't stored, and everything is deleted after 90 days. The
text of answers about somebody's own document is never sent. The ratings come from whoever felt
like clicking, so they point to bad answers, but the eval measures the quality.
