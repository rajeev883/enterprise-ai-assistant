# Deployment design notes

Each note covers what was chosen, why, and what a larger production system might do
differently.

## One server with Docker Compose

The same containers run on a laptop and on the server, so what was tested is what is
online. Free platforms that host single containers don't fit: twelve containers, half of
them with data, would need several paid plans. The price is one point of failure, and a
short break at each update. A company would use managed databases and run the services on
several machines, for example with Kubernetes.

## A second Compose file holds only the differences

`docker-compose.prod.yml` adds Caddy, restarts after a crash or a reboot, and a limit on the
size of logs. `COMPOSE_FILE` in the server's `.env` selects both files, so the commands stay
the same as on a laptop.

## Only Caddy is public

Two layers keep the rest closed: the host's firewall lets in only SSH and the web ports,
and Docker binds every other port to `127.0.0.1`. The second one matters because Docker's rules go
around Ubuntu's own firewall. Grafana, Jaeger and the admin API are reached through SSH.

Caddy gets and renews the certificate by itself, where Nginx needs a second tool. It also
hides Streamlit's metrics and refuses requests over 1 MB, or 6 MB where a PDF is uploaded.

Caddy also serves the privacy page as plain HTML. A Streamlit page is empty until its JavaScript
runs, so a crawler or a reviewer's tool might see nothing there.

## Limits for strangers sit in front of Streamlit

Streamlit accepts connections and files from anybody, before the sign-in. `ui/app/guard.py`
limits both for each visitor. A plugin for Caddy could limit requests too, but it can't count
open pages, and Caddy would have to be built on the server. See [security.md](security.md).

## A setup script that can run again

Each step first checks if it is already done, so the same command installs, updates and
carries on after an error. It checks that the name leads to this server before Caddy asks
for a certificate, because Let's Encrypt makes you wait after a few failures. For more than one
server, Terraform and Ansible would do this job.

## Secrets stay on the server

The script makes the passwords, writes them to `.env`, and lets only the administrator read
that file. Nobody has to invent or copy them. A company would keep them in a store such as
AWS Secrets Manager, which can also replace them regularly.

## Starting without Hugging Face

The search models are in the image, but the library still asked Hugging Face for updates at
each start. Without an answer, document search didn't come up within two minutes, and the
agents not at all. On the server it now works offline.

## Images are built on the server

This needs no registry and no credentials for one, but takes 10 to 20 minutes the first time and
puts load on a running site. The next step would be to build in GitHub Actions and
only download on the server.
