# Put it online

One Ubuntu server runs everything. [Caddy](https://caddyserver.com) answers on the site's
name with HTTPS and passes requests to the UI. Nothing else is open to the internet.

The server needs 2 CPUs, 8 GB of memory and 30 GB of disk, x86 or ARM. This guide uses AWS.
On any other host, start at [step 2](#2-give-it-a-name).

## 1. The server, on AWS

A new account gets $100 of credit, up to $100 more for trying five services, and six months
to use it. With the **Free** plan nothing is charged: when the credit is gone, the site
stops. This server costs about $80 a month in Mumbai, so $100 lasts about 5 weeks.
[AWS's terms](https://aws.amazon.com/free/faqs/), checked in December 2026.

In the AWS console, open **CloudShell** (bottom left) and paste:

```
git clone https://github.com/rajeev883/enterprise-ai-assistant.git
cd enterprise-ai-assistant
./deploy/aws.sh create
```

This makes a server with a fixed address and opens it for SSH and the web only. It ends by
showing the address. If CloudShell says "Unable to create the environment", AWS may still be
checking the new account.

## 2. Give it a name

Google's login needs a name, not a bare IP address. A domain of your own works. A free
alternative is a name at [DuckDNS](https://www.duckdns.org): add one, and set its **current
ip** to the server's address. DuckDNS fills in your own computer's address at first.

## 3. The login

Create the Google client as in [the UI's guide](../ui/README.md#turn-on-the-login), with the
redirect address `https://your-name.duckdns.org/oauth2callback`. Under **Audience**, add
everyone who may sign in, yourself included, as a **test user**. There can be 100. Google
offers **Publish app** only once its **Branding** page is complete. That page asks for a home page
and a privacy policy: once the site runs, they are `https://your-name.duckdns.org` and
`https://your-name.duckdns.org/privacy`. Guests don't need Google at all, see
[the UI's guide](../ui/README.md#let-guests-try-it).

## 4. Install

On AWS, connect from CloudShell with `./deploy/aws.sh connect`. Then, on the server, run
`tmux` first, which keeps the install going if the connection breaks, and then:

```
git clone https://github.com/rajeev883/enterprise-ai-assistant.git
cd enterprise-ai-assistant
sudo ./deploy/setup.sh
```

It asks for the name, your Google address, the Google client, and the keys of the AI
providers. It makes all other secrets itself, builds and starts the containers, creates a
team with a key, loads the example documents, and checks that the site answers. That takes
about half an hour. If something is missing, it says what. Run it again to carry on. After
a lost connection, connect again and run `tmux attach`.

On AWS, `./deploy/aws.sh bedrock-key` in CloudShell adds a fast provider that is paid from the
same credit as the server. The key works for 180 days, then run it again.

At the end it shows how to see the key for the Admin page.

## 5. Look after it

| To | Run on the server, in `enterprise-ai-assistant` |
|---|---|
| Update to the latest version | `git pull && sudo ./deploy/setup.sh` |
| Change a setting, such as `ALLOWED_EMAILS` | `sudo nano .env`, then `sudo ./deploy/setup.sh` |
| See the Admin key | `sudo grep ADMIN_API_KEY .env` |
| Replace the Admin key | `sudo sed -i '/^ADMIN_API_KEY=/d' .env`, then `sudo ./deploy/setup.sh` |
| See what runs | `sudo docker compose ps` |
| Make or replace the Amazon Bedrock key | In CloudShell instead: `./deploy/aws.sh bedrock-key` |
| Read the logs | `sudo docker compose logs --tail 50` |
| Back up the database | `sudo docker compose exec -T postgres pg_dump -U assistant assistant > backup.sql` |

To save credit, run `./deploy/aws.sh stop` in CloudShell while nobody needs the site. After
`./deploy/aws.sh start`, everything comes back by itself within a few minutes. A stopped
server still costs about $0.20 a day for its disk and address.

Grafana and the traces have no login, so they aren't public. To see them, run this on your own
computer, then open <http://localhost:3100> and <http://localhost:16700>. The Admin page has
the same command and both links, under its live charts. On AWS, first download the key from
CloudShell: **Actions**, **Download file**, `assistant-key.pem`.

```
ssh -i assistant-key.pem -L 3100:localhost:3000 -L 16700:localhost:16686 ubuntu@your-name.duckdns.org
```

## Files

| Path | Contents |
|---|---|
| `aws.sh` | Creates, stops and starts the server on AWS, and makes the Bedrock key |
| `setup.sh` | Installs and updates, on the server |
| `Caddyfile` | HTTPS, and what the internet may reach |
| `site/privacy.html` | The privacy page |
| `../docker-compose.prod.yml` | What differs from your own computer |

The reasoning is in [docs/deployment-design.md](../docs/deployment-design.md).
