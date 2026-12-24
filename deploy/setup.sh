#!/usr/bin/env bash
# Puts the assistant online on an Ubuntu server:  sudo ./deploy/setup.sh
#
# Run it again at any time: to update after `git pull`, or to carry on after an error. It
# asks only for what .env doesn't have yet, and never changes a value that is there.
set -euo pipefail
cd "$(dirname "$0")/.."

GATEWAY=http://localhost:8000

say() { printf '\n== %s\n' "$*"; }
stop() {
  printf '\nStopped: %s\n' "$1" >&2
  shift
  if (($#)); then printf '%s\n' "$@" >&2; fi
  exit 1
}

# --- .env ---

value() { sed -n "s/^$1=//p" .env | tail -n 1; }

store() { # name value
  local rest
  rest=$(grep -v "^$1=" .env || true)
  printf '%s\n%s=%s\n' "$rest" "$1" "$2" > .env
}

ask() { # name question
  local answer=
  [[ -n $(value "$1") ]] && return
  while [[ -z $answer ]]; do
    read -rp "$2: " answer || stop "No answer for $1."
    answer=${answer//[[:space:]]/}
  done
  store "$1" "$answer"
}

ask_optional() { # name question
  local answer
  # An empty line in .env means "asked before, not wanted".
  grep -q "^# asked $1\$" .env && return
  if [[ -z $(value "$1") ]]; then
    read -rp "$2 (Enter to skip): " answer || stop "No answer for $1."
    answer=${answer//[[:space:]]/}
    if [[ -n $answer ]]; then store "$1" "$answer"; fi
  fi
  echo "# asked $1" >> .env
}

make_up() { # name
  if [[ -z $(value "$1") ]]; then store "$1" "$(openssl rand -hex 32)"; fi
}

fill_in_env() {
  local first=
  if [[ ! -f .env ]]; then
    install -m 600 .env.example .env
    first=yes
  fi
  chmod 600 .env
  # Postgres takes its password only when the database is created, so set it right then.
  if [[ -n $first ]]; then store POSTGRES_PASSWORD "$(openssl rand -hex 32)"; fi
  store COMPOSE_FILE docker-compose.yml:docker-compose.prod.yml
  store COMPOSE_PROFILES agents,observability

  say "Settings (paste each value, then press Enter)"
  ask SITE_ADDRESS "Name of the site, such as my-assistant.duckdns.org"
  local site
  site=$(value SITE_ADDRESS)
  site=${site#http*://}
  store SITE_ADDRESS "${site%%/*}"
  ask ADMIN_EMAILS "Your own Google address"
  ask GOOGLE_CLIENT_ID "Google client ID"
  ask GOOGLE_CLIENT_SECRET "Google client secret"
  ask_optional BEDROCK_API_KEY "Amazon Bedrock API key"
  ask_optional GEMINI_API_KEY "Gemini API key"
  ask_optional GROQ_API_KEY "Groq API key"
  ask_optional CLOUDFLARE_API_TOKEN "Cloudflare Workers AI token"
  if [[ -n $(value CLOUDFLARE_API_TOKEN) ]]; then
    ask CLOUDFLARE_ACCOUNT_ID "Cloudflare account ID"
  fi
  ask_optional OPENROUTER_API_KEY "OpenRouter API key"
  # NVIDIA isn't asked for: its free keys are for testing only, not for a public site.
  if [[ -z $(value BEDROCK_API_KEY)$(value GEMINI_API_KEY)$(value GROQ_API_KEY)$(value CLOUDFLARE_API_TOKEN)$(value OPENROUTER_API_KEY)$(value CEREBRAS_API_KEY)$(value MISTRAL_API_KEY)$(value OPENAI_API_KEY)$(value ANTHROPIC_API_KEY) ]]; then
    sed -i '/^# asked /d' .env
    stop "The assistant needs the key of at least one AI provider." "Run this script again."
  fi
  ask_optional ALLOWED_EMAILS "Who else may sign in: addresses with commas between, or * for anyone"
  ask_optional GUEST_QUESTIONS "Questions a day for each guest without an account, such as 5"
  ask_optional CONTACT_EMAIL "Email address to show publicly on the privacy page"
  make_up AUTH_SECRET
  make_up ADMIN_API_KEY
  make_up GRAFANA_ADMIN_PASSWORD
}

# --- the server ---

install_docker() {
  if docker compose version > /dev/null 2>&1; then return; fi
  say "Installing Docker"
  apt-get update -q
  apt-get install -qy docker.io docker-buildx docker-compose-v2 curl jq openssl
}

check_name() {
  local site here there
  site=$(value SITE_ADDRESS)
  here=$(curl -4 -fsS --max-time 10 https://checkip.amazonaws.com || true)
  there=$(getent ahostsv4 "$site" | awk 'NR == 1 {print $1}' || true)
  if [[ -z $here || $here == "$there" ]]; then return; fi
  # Asking for a certificate now would fail, and after five failures there is an hour's wait.
  stop "$site leads to ${there:-no address}, but this server is $here." \
    "Set the address of the name to $here, wait a minute, then run this script again."
}

# --- the assistant ---

admin() { # path, then options for curl
  local path=$1
  shift
  curl -fsS "$GATEWAY/admin$path" -H @<(echo "X-Admin-Key: $(value ADMIN_API_KEY)") \
    -H "Content-Type: application/json" "$@"
}

make_team() {
  [[ -n $(value GATEWAY_API_KEY) ]] && return
  say "Creating a team and its key"
  local team
  team=$(admin /teams | jq -r '[.[] | select(.name == "website")][0].id // empty')
  if [[ -z $team ]]; then
    team=$(admin /teams -d '{"name": "website", "monthly_budget_usd": 10}' | jq -r .id)
  fi
  store GATEWAY_API_KEY "$(admin "/teams/$team/keys" -X POST | jq -r .key)"
}

load_documents() {
  local passages
  passages=$(curl -fsS http://localhost:8001/health | jq .passages)
  if ((passages > 0)); then return; fi
  say "Loading the example documents (about 10 minutes)"
  docker compose exec -T rag python -m eval.fetch_corpus
}

check_site() {
  local site
  site=$(value SITE_ADDRESS)
  say "Checking https://$site"
  for _ in {1..24}; do
    if curl -fsS --max-time 5 "https://$site/_stcore/health" > /dev/null 2>&1; then
      say "Ready: https://$site"
      # The key itself isn't shown, because people send this output to others for help.
      echo "The Admin page asks for a key. To see it: sudo grep ADMIN_API_KEY .env"
      return
    fi
    sleep 5
  done
  docker compose logs --tail 5 caddy
  stop "The assistant runs, but https://$site doesn't answer." \
    "Most often, the host's own firewall still blocks ports 80 and 443. Open both there," \
    "then run: sudo docker compose restart caddy"
}

((EUID == 0)) || stop "This needs administrator rights." "Run: sudo ./deploy/setup.sh"
install_docker
fill_in_env
check_name
say "Building and starting (10 to 20 minutes the first time)"
# Security updates of the databases and of Caddy. Without this, the first version stays.
docker compose pull --quiet --ignore-buildable || echo "Couldn't look for newer versions. Going on."
docker compose up -d --build --wait gateway
make_team
docker compose up -d --build --wait
docker compose restart caddy  # it reads a changed Caddyfile only when it starts
load_documents
check_site
