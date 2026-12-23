# Put it online

One Ubuntu server runs everything. [Caddy](https://caddyserver.com) answers on the site's
name with HTTPS and passes requests to the UI. Nothing else is open to the internet.

The server needs 2 CPUs, 8 GB of memory and 30 GB of disk, x86 or ARM. This guide uses AWS.
On any other host, start at [step 2](#2-give-it-a-name).

## 1. The server, on AWS

A new account gets $100 of credit, up to $100 more for trying five services, and six months
to use it. With the **Free** plan nothing is charged: when the credit is gone, the site
stops. This server costs about $80 a month in Mumbai, so the credit lasts 5 to 10 weeks.
[AWS's terms](https://aws.amazon.com/free/faqs/), checked in December 2026.

In the AWS console, open **EC2** and choose **Launch instance**:

| Setting | Value |
|---|---|
| Image | Ubuntu Server 24.04 LTS, 64-bit (x86) |
| Instance type | `m7i-flex.large` |
| Key pair | Create one and keep the `.pem` file. Step 5 uses it |
| Network settings | Tick SSH, HTTPS and HTTP |
| Storage | 30 GB, gp3 |

Then, under **Elastic IPs**, allocate an address and associate it with the instance.
Otherwise the address changes each time the server is stopped.

## 2. Give it a name

Google's login needs a name, not a bare IP address. A domain of your own works. A free
alternative is a name at [DuckDNS](https://www.duckdns.org): add one, and set its **current
ip** to the server's address. DuckDNS fills in your own computer's address at first.

## 3. The login

Create the Google client as in [the UI's guide](../ui/README.md#turn-on-the-login), with the
redirect address `https://your-name.duckdns.org/oauth2callback`. Under **Audience**, choose
**Publish app**, so that people other than you can sign in.

## 4. Install

On AWS, select the instance and choose **Connect**, then **EC2 Instance Connect**. In the
terminal that opens:

```
git clone https://github.com/rajeev883/enterprise-ai-assistant.git
cd enterprise-ai-assistant
sudo ./deploy/setup.sh
```

It asks for the name, your Google address, the Google client, and the keys of the AI
providers. It makes all other secrets itself, builds and starts the containers, creates a
team with a key, loads the example documents, and checks that the site answers. That takes
about half an hour. If something is missing, it says what. Run it again to carry on.

At the end it shows the key for the Admin page.

## 5. Look after it

| To | Run on the server, in `enterprise-ai-assistant` |
|---|---|
| Update to the latest version | `git pull && sudo ./deploy/setup.sh` |
| Change a setting, such as `ALLOWED_EMAILS` | `sudo nano .env`, then `sudo ./deploy/setup.sh` |
| See the Admin key again | `sudo grep ADMIN_API_KEY .env` |
| See what runs | `sudo docker compose ps` |
| Read the logs | `sudo docker compose logs --tail 50` |
| Back up the database | `sudo docker compose exec -T postgres pg_dump -U assistant assistant > backup.sql` |

To save credit, stop the instance in the AWS console while nobody needs the site. After a
start, everything comes back by itself within a few minutes.

Grafana and the traces have no login, so they aren't public. To see them, run this on your own
computer, then open <http://localhost:3000> and <http://localhost:16686>. Your local
containers must be stopped, because they use the same ports.

```
ssh -i your-key.pem -L 3000:localhost:3000 -L 16686:localhost:16686 ubuntu@your-name.duckdns.org
```

## Files

| Path | Contents |
|---|---|
| `setup.sh` | Installs and updates |
| `Caddyfile` | HTTPS, and what the internet may reach |
| `../docker-compose.prod.yml` | What differs from your own computer |

The reasoning is in [docs/deployment-design.md](../docs/deployment-design.md).
