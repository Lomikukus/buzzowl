#!/usr/bin/env bash
# Buzzowl installer — one command from a fresh machine to a running app.
#
#   ./install.sh              install (first time) or start (every time after)
#   ./install.sh stop         stop the containers; your data stays
#   ./install.sh status       what is running, and the link to open
#   ./install.sh link         print the link to open (setup link on a fresh install)
#
# Options:
#   --no-browser   skip the page-rendering browser containers (saves ~2.5 GB and
#                  ~1.2 GB RAM; agents then read pages over plain HTTP)
#   --no-open      do not open a web browser when done
#   --env-only     only write .env, start nothing
#
# You never edit a file: the secrets the containers share are generated here,
# and everything a person has to provide (their account, the AI model key, the
# Telegram bot) is entered in the app. Running it again is safe — existing
# secrets and data are kept.
#
# Needs Docker (with Compose v2) or Podman (with compose). Works on macOS and
# Linux, on Apple Silicon / ARM and on x86_64.

set -euo pipefail

REPO_URL="${BUZZOWL_REPO_URL:-https://github.com/Lomikukus/buzzowl.git}"
APP_URL="http://localhost:8000"
HEALTH_URL="http://127.0.0.1:8000/api/health"
WAIT_SECONDS="${BUZZOWL_WAIT_SECONDS:-900}"     # first start builds images: allow 15 minutes

say()  { printf '%s\n' "$*"; }
step() { printf '\n==> %s\n' "$*"; }
warn() { printf 'Note: %s\n' "$*" >&2; }
fail() { printf '\nInstall stopped: %s\n' "$*" >&2; exit 1; }

usage() {
  cat <<'USAGE'
Buzzowl installer

  ./install.sh              install (first time) or start (every time after)
  ./install.sh stop         stop the containers; your data stays
  ./install.sh status       what is running, and the link to open
  ./install.sh link         print the link to open (setup link on a fresh install)

Options:
  --no-browser   skip the page-rendering browser containers (saves ~2.5 GB of
                 disk and ~1.2 GB of memory; agents read pages over plain HTTP)
  --no-open      do not open a web browser when done
  --env-only     only write .env, start nothing

On a server people reach over the internet:
  --domain NAME  serve Buzzowl at https://NAME with an automatic certificate.
                 NAME must already point at this server, and ports 80 and 443
                 must be open. Remembered for later starts.
  --domain off   back to local-only (http://localhost:8000)

Needs Docker (with Compose v2) or Podman (with compose).
USAGE
}

# --------------------------------------------------------------------------
# Arguments
# --------------------------------------------------------------------------
COMMAND="start"
WITH_BROWSER=1
OPEN_BROWSER=1
ENV_ONLY=0
DOMAIN=""            # '' = leave as it is, 'off' = back to local-only, else the public name
while [ "$#" -gt 0 ]; do
  case "$1" in
    start|stop|status|link) COMMAND="$1" ;;
    --no-browser) WITH_BROWSER=0 ;;
    --no-open)    OPEN_BROWSER=0 ;;
    --env-only)   ENV_ONLY=1 ;;
    --domain)     [ "$#" -ge 2 ] || fail "--domain needs a name, e.g. --domain buzzowl.example.com"
                  DOMAIN="$2"; shift ;;
    --domain=*)   DOMAIN="${1#--domain=}" ;;
    -h|--help)    usage; exit 0 ;;
    *) fail "unknown option '$1' (try ./install.sh --help)" ;;
  esac
  shift
done
ORIGINAL_ARGS=("$COMMAND")
[ "$WITH_BROWSER" = 1 ] || ORIGINAL_ARGS+=(--no-browser)
[ "$OPEN_BROWSER" = 1 ] || ORIGINAL_ARGS+=(--no-open)
[ "$ENV_ONLY" = 0 ] || ORIGINAL_ARGS+=(--env-only)
[ -z "$DOMAIN" ] || ORIGINAL_ARGS+=(--domain "$DOMAIN")

# --------------------------------------------------------------------------
# Where the app lives. Piped from the web (curl … | bash) there is no checkout
# yet: fetch one, then hand over to the copy inside it.
# --------------------------------------------------------------------------
SCRIPT_DIR=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
  SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi
if [ -z "$SCRIPT_DIR" ] || [ ! -f "$SCRIPT_DIR/docker-compose.yml" ]; then
  TARGET="${BUZZOWL_DIR:-$PWD/buzzowl}"
  if [ ! -f "$TARGET/docker-compose.yml" ]; then
    command -v git >/dev/null 2>&1 || fail "git is needed to download Buzzowl. Install git and run this again."
    step "Downloading Buzzowl into $TARGET"
    git clone --depth 1 "$REPO_URL" "$TARGET"
  fi
  exec bash "$TARGET/install.sh" "${ORIGINAL_ARGS[@]}"
fi
cd "$SCRIPT_DIR"

# --------------------------------------------------------------------------
# .env — generated, never edited by hand
# --------------------------------------------------------------------------
rand_hex() {
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex 32
  else
    head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n'
  fi
}

# Value of KEY in .env ('' when absent or blank). Never printed to the screen.
env_get() {
  [ -f .env ] || return 0
  awk -F= -v k="$1" '$1 == k { sub(/^[^=]*=/, ""); v = $0 } END { print v }' .env
}

# Set KEY only when it is absent or blank — an existing value is never replaced.
env_fill() {
  local key="$1" value="$2" tmp
  [ -n "$(env_get "$key")" ] && return 0
  tmp="$(mktemp .env.XXXXXX)"
  chmod 600 "$tmp"
  if [ -f .env ] && grep -q "^${key}=" .env; then
    awk -v k="$key" -v v="$value" 'BEGIN { FS = OFS = "=" } $1 == k { print k "=" v; next } { print }' .env > "$tmp"
  else
    { [ -f .env ] && cat .env; printf '%s=%s\n' "$key" "$value"; } > "$tmp"
  fi
  mv "$tmp" .env
}

# Set KEY to VALUE, replacing what is there. Only for what the person running
# the installer asked for on the command line (--domain), never for secrets.
env_put() {
  local key="$1" value="$2" tmp
  tmp="$(mktemp .env.XXXXXX)"
  chmod 600 "$tmp"
  { [ -f .env ] && grep -v "^${key}=" .env || true; printf '%s=%s\n' "$key" "$value"; } > "$tmp"
  mv "$tmp" .env
}

env_del() {
  local tmp
  [ -f .env ] && grep -q "^${1}=" .env || return 0
  tmp="$(mktemp .env.XXXXXX)"
  chmod 600 "$tmp"
  grep -v "^${1}=" .env > "$tmp" || true
  mv "$tmp" .env
}

# --domain: switch HTTPS on (or off). COMPOSE_FILE in .env makes every later
# start - with this script or with plain `docker compose` - include the HTTPS
# file, so the choice is made once.
apply_domain() {
  [ -n "$DOMAIN" ] || return 0
  if [ "$DOMAIN" = "off" ]; then
    env_del BUZZOWL_DOMAIN
    env_del COMPOSE_FILE
    say "HTTPS front switched off: Buzzowl is local-only again."
    return 0
  fi
  DOMAIN="$(printf '%s' "$DOMAIN" | tr 'A-Z' 'a-z')"
  case "$DOMAIN" in
    http://*|https://*|*/*) fail "give the bare name, without https:// or a path: --domain buzzowl.example.com" ;;
  esac
  if ! printf '%s' "$DOMAIN" | grep -Eq '^([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}$'; then
    if printf '%s' "$DOMAIN" | grep -Eq '^[0-9.]+$|:'; then
      fail "'$DOMAIN' is an IP address. Certificates are issued for names: point a (sub)domain at this server and pass that."
    fi
    [ "$DOMAIN" = "localhost" ] || fail "'$DOMAIN' does not look like a domain name (expected something like buzzowl.example.com)."
  fi
  env_put BUZZOWL_DOMAIN "$DOMAIN"
  env_put COMPOSE_FILE "docker-compose.yml:docker-compose.https.yml"
  say "HTTPS front switched on for $DOMAIN."
}

write_env() {
  local fresh=0 had_token arch
  if [ ! -f .env ]; then
    fresh=1
    umask 077
    cat > .env <<'EOF'
# Written by ./install.sh. You do not need to edit this file.
# Your account, the AI model key and the Telegram bot are set up in the app.
# Keep this file: BUZZOWL_SECRET_KEY encrypts the keys saved in the app, and
# they cannot be read again without it. (.env.example lists every option an
# operator can add here.)
EOF
  fi
  chmod 600 .env
  had_token="$(env_get AGENT_SERVICE_TOKEN)"

  env_fill AGENT_SERVICE_TOKEN "$(rand_hex)"
  # The key that encrypts saved API keys. On an install that already ran
  # without one, saved keys are encrypted with a key derived from the service
  # token — adding a new secret now would make them unreadable. So it is only
  # generated when nothing can have been encrypted yet.
  if [ -z "$(env_get BUZZOWL_SECRET_KEY)" ]; then
    if [ "$fresh" = 1 ] || [ -z "$had_token" ]; then
      env_fill BUZZOWL_SECRET_KEY "$(rand_hex)"
    else
      warn "this install runs without BUZZOWL_SECRET_KEY; leaving it that way so saved keys stay readable."
    fi
  fi
  env_fill SEARXNG_SECRET "$(rand_hex)"

  # The browser image is built for this machine's processor.
  arch="$(uname -m)"
  case "$arch" in
    arm64|aarch64) env_fill CAMOFOX_ARCH aarch64; env_fill CAMOFOX_BUILD_ARCH arm64 ;;
    x86_64|amd64)  env_fill CAMOFOX_ARCH x86_64;  env_fill CAMOFOX_BUILD_ARCH x86_64 ;;
    *) warn "unknown processor type '$arch' — the page browser may not build; use --no-browser if it fails." ;;
  esac

  mkdir -p data
  if [ "$fresh" = 1 ]; then say "Created .env with fresh secrets."; else say "Kept your existing .env (filled in anything missing)."; fi
  apply_domain
}

# --------------------------------------------------------------------------
# Container engine
# --------------------------------------------------------------------------
COMPOSE=()
ENGINE=""
find_engine() {
  local want="${BUZZOWL_ENGINE:-}"
  if [ "$want" != "podman" ] && command -v docker >/dev/null 2>&1 \
     && docker compose version >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
    COMPOSE=(docker compose); ENGINE="docker"; return 0
  fi
  if [ "$want" != "docker" ] && command -v podman >/dev/null 2>&1 \
     && podman compose version >/dev/null 2>&1 && podman info >/dev/null 2>&1; then
    COMPOSE=(podman compose); ENGINE="podman"; return 0
  fi
  if command -v docker >/dev/null 2>&1 && ! docker info >/dev/null 2>&1; then
    if docker info 2>&1 | grep -qi "permission denied"; then
      fail "your user may not use Docker yet. Run 'sudo usermod -aG docker \$USER', log out and in again, then run this again."
    fi
    fail "Docker is installed but not running. Start Docker Desktop (or: sudo systemctl start docker) and run this again."
  fi
  if command -v podman >/dev/null 2>&1 && ! podman info >/dev/null 2>&1; then
    fail "Podman is installed but its machine is not running. Run 'podman machine start' and run this again."
  fi
  if command -v docker >/dev/null 2>&1 || command -v podman >/dev/null 2>&1; then
    fail "the compose plugin is missing. Install 'docker compose' (Compose v2) or 'podman compose' and run this again."
  fi
  fail "Docker was not found. Install Docker (https://docs.docker.com/get-docker/) or Podman, then run this again."
}

compose() { "${COMPOSE[@]}" "$@"; }

# One SQL value from the app's database, '' when the database is not reachable.
db_value() {
  compose exec -T db psql -U whisper -d whisper -Atc "$1" 2>/dev/null | tr -d '\r' | head -n 1 || true
}

http_ok() {
  if command -v curl >/dev/null 2>&1; then
    curl -fsS -m 5 -o /dev/null "$HEALTH_URL" 2>/dev/null
  elif command -v wget >/dev/null 2>&1; then
    wget -q -T 5 -O /dev/null "$HEALTH_URL" 2>/dev/null
  else
    compose exec -T server python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('$HEALTH_URL', timeout=5).status == 200 else 1)" >/dev/null 2>&1
  fi
}

port_busy() { (exec 3<>/dev/tcp/127.0.0.1/8000) 2>/dev/null; }

preflight() {
  local mem_gb=""
  if [ -r /proc/meminfo ]; then
    mem_gb=$(awk '/^MemTotal:/ { printf "%d", $2 / 1048576 }' /proc/meminfo)
  elif command -v sysctl >/dev/null 2>&1; then
    mem_gb=$(( $(sysctl -n hw.memsize 2>/dev/null || echo 0) / 1073741824 ))
  fi
  if [ -n "$mem_gb" ] && [ "$mem_gb" -gt 0 ] && [ "$mem_gb" -lt 6 ]; then
    warn "this machine has about ${mem_gb} GB of memory; Buzzowl wants about 4 GB for itself. Consider --no-browser."
  fi
  # Something else on port 8000 would make the app unreachable with no clear error.
  if port_busy && ! http_ok; then
    fail "port 8000 is already used by another program. Stop it and run this again."
  fi
}

wait_until_up() {
  local waited=0
  printf 'Waiting for Buzzowl to answer'
  until http_ok; do
    if [ "$waited" -ge "$WAIT_SECONDS" ]; then
      printf '\n'
      fail "Buzzowl did not answer after $((WAIT_SECONDS / 60)) minutes. See what it says with: ${COMPOSE[*]} logs --tail 50 server"
    fi
    printf '.'
    sleep 5
    waited=$((waited + 5))
  done
  printf ' up.\n'
}

# The link a person opens. A fresh install has no account yet: the server made a
# one-time setup key on first start, and the link carries it after the '#', where
# it is never sent to a server or written to an access log.
the_link() {
  local orgs key base domain
  base="$APP_URL"
  domain="$(env_get BUZZOWL_DOMAIN)"
  if [ -n "$domain" ]; then
    base="https://$domain"
    [ "$(env_get BUZZOWL_HTTPS_PORT)" = "" ] || base="$base:$(env_get BUZZOWL_HTTPS_PORT)"
  fi
  orgs="$(db_value 'SELECT COUNT(*) FROM orgs')"
  if [ -z "$orgs" ]; then say "$base/login"; return 0; fi
  if [ "$orgs" != "0" ]; then say "$base/login"; return 0; fi
  key="$(db_value "SELECT reg_key FROM registration_keys WHERE used_at IS NULL AND (expires_at IS NULL OR expires_at > NOW()) ORDER BY id LIMIT 1")"
  if [ -n "$key" ]; then say "$base/login#setup=$key"; else say "$base/login"; fi
}

open_in_browser() {
  [ "$OPEN_BROWSER" = 1 ] || return 0
  [ -z "${SSH_CONNECTION:-}" ] || return 0          # a remote shell has no browser to open
  if command -v open >/dev/null 2>&1 && [ "$(uname -s)" = "Darwin" ]; then
    open "$1" >/dev/null 2>&1 || true
  elif command -v xdg-open >/dev/null 2>&1 && [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
    xdg-open "$1" >/dev/null 2>&1 || true
  fi
}

finish() {
  local link fresh=0
  link="$(the_link)"
  case "$link" in *"#setup="*) fresh=1 ;; esac
  say ""
  say "Buzzowl is running."
  say ""
  if [ "$fresh" = 1 ]; then
    say "  Create your account here (one-time link, do not share it):"
    say "    $link"
    say ""
    say "  After that the app asks for your AI model key — that is the whole setup."
  else
    say "  Open:  $link"
  fi
  if [ -n "$(env_get BUZZOWL_DOMAIN)" ]; then
    say ""
    say "  The first visit can take a minute while the certificate is issued. If the"
    say "  page does not load: the name must point at this server, and ports 80 and"
    say "  443 must be open in the server's firewall and in the cloud's network rules."
    say "  What the HTTPS front says:   ${COMPOSE[*]} logs --tail 30 caddy"
  elif [ -n "${SSH_CONNECTION:-}" ]; then
    say ""
    say "  This is a remote machine and Buzzowl only listens on it locally. From your"
    say "  own computer run:   ssh -L 8000:localhost:8000 <this server>"
    say "  and then open the link above in your browser. (To serve it on the internet"
    say "  with HTTPS instead:   ./install.sh --domain your.name.example)"
  fi
  say ""
  say "  Stop it:    ./install.sh stop        Start again:  ./install.sh"
  open_in_browser "$link"
}

# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------
case "$COMMAND" in
  stop)
    find_engine
    step "Stopping Buzzowl (your data stays)"
    compose stop
    say "Stopped. Start it again with ./install.sh"
    ;;
  status)
    find_engine
    compose ps
    say ""
    if http_ok; then say "Buzzowl is running:  $(the_link)"; else say "Buzzowl is not answering. Start it with ./install.sh"; fi
    ;;
  link)
    find_engine
    http_ok || fail "Buzzowl is not running. Start it with ./install.sh"
    the_link
    ;;
  start)
    step "Preparing settings"
    write_env
    if [ "$ENV_ONLY" = 1 ]; then exit 0; fi

    find_engine
    say "Using $ENGINE."
    preflight

    # Buzzowl's own images are rebuilt on every start, so an updated checkout
    # takes effect. The page browser comes from a third-party repository and
    # never changes between starts: compose builds it only when it is missing.
    if [ "$WITH_BROWSER" = 1 ]; then
      step "Building Buzzowl (the first time takes 10–20 minutes and downloads about 4 GB)"
      compose build server agent-pi browser-service
      step "Starting Buzzowl"
      compose up -d --remove-orphans
    else
      step "Building Buzzowl without the page browser"
      compose build server agent-pi
      step "Starting Buzzowl"
      if [ -n "$(env_get BUZZOWL_DOMAIN)" ]; then
        compose up -d --remove-orphans db searxng server agent-pi caddy
      else
        compose up -d --remove-orphans db searxng server agent-pi
      fi
    fi

    step "Checking that it answers"
    wait_until_up
    finish
    ;;
esac
