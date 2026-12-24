# Security

What protects the public site, what a check on 24 December 2026 found, and what is still open.
Nobody outside the project has tested it yet.

## What an attacker would try

| Attack | What stops it |
|---|---|
| Steal the keys of the AI providers | They are only in `.env` on the server (readable by root) and in the gateway's container. The UI, the only part that visitors reach, never has them. Provider messages about refused keys are not passed on |
| Find keys on GitHub | `.env` was never committed. GitHub scans the repository and blocks pushes that contain a known kind of key |
| Open the Admin page | A Google login with an address from `ADMIN_EMAILS`, and then the Admin key |
| Pose as somebody else | Google's checked address decides. The UI signs a token for one minute, and the other services read the person from that token only |
| Use up the AI budget | Guests: 5 questions a day per network, 30 for all. Signed in: `PERSON_QUESTIONS` and `TASKS_PER_DAY`. All together: the gateway's limits per minute and the team's monthly budget |
| Fill the memory or the queue | `ui/app/guard.py` limits requests, open pages and files for each network and for all. One person can have `TASKS_AT_ONCE` tasks in the queue |
| Keep the CPU busy | PDFs are read in a process of their own with limits on time and memory. No search pattern takes long on a text made for it |
| **Prompt injection:** orders hidden in a document or a ticket | Documents are marked as data, and can't close that mark. Each sentence of an answer is checked against its source. An agent can only propose an email or a change: a person approves it, and email goes only to `ALLOWED_RECIPIENTS` |
| Carry data out with a link or an image | Links and images are removed from answers and documents, and the browser refuses to load anything from another site |
| Break into one container and move on | Caddy reaches only the UI. ChromaDB reaches nothing and is reached by three services. Our own containers don't run as root |

Prompt injection can't be ruled out, because a model may always believe a text. So the design
assumes that it happens: what the model says is checked, and what it wants to do is approved.

## Found and fixed on 24 December 2026

Tried on a private copy, never on the live site.

| Finding | Before | After |
|---|---|---|
| Files without signing in | 40 files of 5 MB were all kept: 66 MB of memory became 317 MB, of 384 MB | 8 are kept, 32 refused |
| Open pages from one address | 299 of 300 | 25 of 300 |
| Text that is slow to search, such as `![![![`... | over 4 s for 20,000 characters, with the whole site waiting | under 0.5 s |
| New PDF uploads for a guest after a reload | up to those of all guests | 3 a day per network |
| Questions and tasks of one signed-in person | up to the whole monthly budget | a daily share |

## Known and accepted

- **ChromaDB 1.5.9** has holes without a fixed version (CVE-2026-45829, 45830, 45831, 45833). They
  need access to its API, which only three of our services have.
- **orjson 3.13.0**, which ChromaDB's client uses, has some too (CVE-2026-111182, 111186, 111189,
  120506). It only handles what document search and the agents exchange with ChromaDB. Visitors
  don't send it anything directly, and uploaded PDFs don't go there. Notes about the tasks of
  signed-in people do.
- **Pillow 13.0.0** (CVE-2026-137940) comes with Streamlit. The hole is in a function that we don't use.
- The weekly check warns about holes like these, and fails when there is a version without them.
- **The limits per network** hit an office behind one address together, and an attacker with many
  addresses gets around them. The totals then protect the budget, but guests may find the demo
  used up. Against a large attack, only a service in front of the server helps, such as Cloudflare.

## Still open

- Port 22 accepts connections from everywhere. A login needs the key file, but limiting the
  port to known addresses is better.
- There are no automatic backups.
- Everyone who may ask sees the same shared documents.
- Keys don't change by themselves. AWS Secrets Manager could do that.

## If a key gets out

Make a new key on the provider's site, put it in `.env` on the server, restart the gateway,
then delete the old key at the provider. Deleting the message or file with the key is not enough.
