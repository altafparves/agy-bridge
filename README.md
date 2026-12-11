# agy-bridge

[![CI](https://github.com/altafparves/agy-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/altafparves/agy-bridge/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](https://www.python.org/)

Lightweight, self-hosted **FastAPI + `tmux` HTTPS bridge** that turns a persistent, pre-calibrated `agy` CLI session into a private, text-in/text-out REST API.

---

## Why `agy-bridge`?

**`agy` is powerful, but it's trapped inside an interactive terminal.**
Every time you switch machines, SSH into a server, or want to call it from a script or custom UI, you'd normally have to install it, log in again, and re-explain your context.

**`agy-bridge` turns a single, persistent `agy` TUI session into your own private HTTPS API.**

What it's great for:

- **Persistent, Pre-Calibrated Brain:** Keep one warm `agy` session running inside `tmux` with your custom instructions, persona, and reference context already loaded—accessible anytime over HTTPS.
- **Zero-Install, Anywhere Access:** Query your assistant from *any* machine (a fresh VPS, a locked-down work laptop, a jump box, or Windows PowerShell) with a single shell one-liner. Nothing installed, no dotfiles modified, nothing written to disk.
- **Scriptable & Composable:** Pipe terminal output into it, hook it into Raycast/Alfred, wire it into bots or custom web frontends (`POST /api/ask`), or automate quick lookups with `curl`.
- **Sandboxed & Self-Hosted:** Runs isolated in `/tmp/agy-sandbox` on your own VPS behind Caddy automatic HTTPS and constant-time `x-api-key` authentication, with `asyncio.Lock()` request serialization so concurrent calls never collide.
- **Stealth / Low-Profile Terminal Mode (Yes, *that* use case too 👀):** Need answers straight in plain terminal output without alt-tabbing to a browser, installing apps, or leaving local traces—whether you're in a minimalist terminal-only workflow or discreetly grabbing a lifeline during a high-stakes session? Paste the one-liner, run `ask: ...`, close the terminal, and zero trace remains.

---

## Architecture

```text
Client (curl / shell function / PowerShell / Web UI / bot)
        │  HTTPS + x-api-key header
        ▼
Caddy (your-domain.example.com, automatic Let's Encrypt TLS)
        │  reverse_proxy 127.0.0.1:8000 (flush_interval -1)
        ▼
FastAPI + Uvicorn (systemd: agy-bridge.service)
        │  asyncio.Lock() + tmux send-keys / capture-pane
        ▼
tmux session: agy-bot (/tmp/agy-sandbox, agy --model <AGY_MODEL>)
```

### How it works under the hood
1. Incoming requests acquire an `asyncio.Lock()` so only one prompt interacts with the `tmux` pane at a time.
2. `agy-bridge` snapshots the current `tmux` pane, sends your prompt via `tmux send-keys`, and polls `capture-pane` until output changes and stabilizes (`STABLE_SECONDS`).
3. ANSI escape sequences, `agy` TUI status bars/dividers, and the echoed prompt are stripped before returning clean plain text or JSON.

---

## API Endpoints

All endpoints except `GET /health` require the `x-api-key` header matching `PROXY_SECRET` in `.env`.

| Method & Path | Auth | Request | Response |
| --- | --- | --- | --- |
| `GET /health` | Public | — | `200 OK` JSON `{"status":"ok","session":"agy-bot","tmux_active":true}` |
| `GET /ask?q=<prompt>` | `x-api-key` | Query string `q` | `text/plain` clean response |
| `GET /ask:<prompt_path>` | `x-api-key` | URL-encoded path | `text/plain` clean response |
| `POST /api/ask` | `x-api-key` | `{"prompt":"..."}` | JSON `{"reply":"..."}` |
| `POST /reset` | `x-api-key` | — | Kills & recreates the `tmux` session in `/tmp/agy-sandbox` |

---

## Quick Start (Local Development)

### Prerequisites
- Python 3.11+
- `tmux`
- `agy` CLI installed and available on your `PATH`

### Install & Run

```bash
git clone https://github.com/altafparves/agy-bridge.git
cd agy-bridge

python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

cp .env.example .env
# Generate a strong random secret and set PROXY_SECRET in .env:
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
```

Start and calibrate the `tmux` session:

```bash
chmod +x start-session.sh
./start-session.sh
```

Inside the attached `tmux` session:
1. Complete `agy` login if prompted.
2. Send any initial calibration or system instructions you want persisted for the session.
3. Detach cleanly **without closing `agy`**: press `Ctrl-b` then `d`.

Start the API server:

```bash
.venv/bin/uvicorn main:app --host 127.0.0.1 --port 8000
```

Verify it's live:

```bash
curl -s http://127.0.0.1:8000/health
```

### Configuration (`.env`)

| Variable | Default | Description |
| --- | --- | --- |
| `PROXY_SECRET` | *(required)* | API key checked via constant-time `hmac.compare_digest` against `x-api-key`. |
| `TMUX_SESSION` | `agy-bot` | Name of the persistent `tmux` session. |
| `TIMEOUT_SECONDS` | `120` | Max seconds to wait for a response before returning `504`. |
| `STABLE_SECONDS` | `2` | Seconds the pane output must remain unchanged before returning. |
| `AGY_MODEL` | `gemini-4-hydrogen-medium` | Model passed to `agy --model` on session start/reset. |

> **Tip — Preloading Context:** If you place reference files in a `./context/` directory next to `start-session.sh`, they are automatically copied into `/tmp/agy-sandbox/context/` when starting a new session.

---

## Production Deployment (Ubuntu VPS + systemd + Caddy)

### 1. Prerequisites & Firewall

```bash
sudo apt-get update
sudo apt-get install -y python3 python3-venv tmux curl

# Allow SSH, HTTP (ACME challenge), and HTTPS
sudo ufw allow 22/tcp
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw --force enable
```

> Ensure your cloud provider's security group / firewall also allows inbound TCP `80` and `443`, and keeps port `8000` closed to the public internet.

### 2. Optional: Free Dynamic DNS with DuckDNS

If you don't have a custom domain, you can point a free DuckDNS subdomain to your VPS IPv4 and keep it updated via cron:

```bash
mkdir -p ~/duckdns
cat > ~/duckdns/duck.sh <<'EOF'
#!/usr/bin/env bash
echo url="https://www.duckdns.org/update?domains=YOUR_SUBDOMAIN&token=YOUR_DUCKDNS_TOKEN&ip=" \
  | curl -k -s -o ~/duckdns/duck.log -K -
EOF
chmod 700 ~/duckdns/duck.sh
~/duckdns/duck.sh && cat ~/duckdns/duck.log   # Should print: OK

(crontab -l 2>/dev/null; echo "*/5 * * * * $HOME/duckdns/duck.sh >/dev/null 2>&1") | crontab -
```

### 3. Install `systemd` Service

Update `User`, `Group`, and paths in `agy-bridge.service` if your username is not `ubuntu`, then enable it:

```bash
sudo cp agy-bridge.service /etc/systemd/system/agy-bridge.service
sudo systemctl daemon-reload
sudo systemctl enable --now agy-bridge
sudo systemctl status agy-bridge
curl -s http://127.0.0.1:8000/health
```

### 4. Reverse Proxy with Caddy (Automatic HTTPS)

#### Option A: Standalone Host Caddy

```bash
sudo apt-get install -y debian-keyring debian-archive-keyring apt-transport-https
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | sudo gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | sudo tee /etc/apt/sources.list.d/caddy-stable.list
sudo apt-get update && sudo apt-get install -y caddy

# Edit Caddyfile to replace your-domain.example.com with your real domain
sudo cp Caddyfile /etc/caddy/Caddyfile
sudo systemctl reload caddy
```

#### Option B: Coexisting with an Existing Docker Caddy

If ports `80`/`443` are already owned by a Dockerized Caddy serving other apps, don't install a second host Caddy. Instead:
1. Ensure the Caddy container can reach the host (`extra_hosts: ["host.docker.internal:host-gateway"]` in its compose file) and bind Uvicorn to `0.0.0.0:8000` (with UFW blocking public access to port `8000`) or the Docker bridge IP.
2. Append this block to your existing `Caddyfile` and reload Caddy:

```caddyfile
your-domain.example.com {
    reverse_proxy host.docker.internal:8000 {
        flush_interval -1
    }
}
```

Verify HTTPS:

```bash
curl -s https://your-domain.example.com/health
```

---

## Zero-Install Client One-Liners

No files written, no dotfiles modified — everything lives strictly in memory for the current terminal session.

### macOS / Linux (`bash` / `zsh`)

Paste once in your terminal:

```bash
export AGY_URL="https://your-domain.example.com"
export AGY_KEY="YOUR_PROXY_SECRET"
ask:() { curl -fsS -G "$AGY_URL/ask" -H "x-api-key: $AGY_KEY" --data-urlencode "q=$*"; echo; }
```

Usage:

```bash
ask: explain TCP 3-way handshake in 3 bullets
```

### Windows PowerShell

Paste once in your PowerShell session:

```powershell
$env:AGY_URL = "https://your-domain.example.com"
$env:AGY_KEY = "YOUR_PROXY_SECRET"
function ask { param([Parameter(ValueFromRemainingArguments=$true)]$q); $enc = [Uri]::EscapeDataString(($q -join ' ')); Invoke-RestMethod -Uri "$env:AGY_URL/ask?q=$enc" -Headers @{"x-api-key"=$env:AGY_KEY} }
```

Usage:

```powershell
ask explain TCP 3-way handshake in 3 bullets
```

### Raw `curl` Examples

```bash
# 1. Plain text via query string
curl -fsS -G "https://your-domain.example.com/ask" \
  -H "x-api-key: YOUR_PROXY_SECRET" \
  --data-urlencode "q=Summarize SOLID principles"

# 2. Plain text via URL path
curl -fsS "https://your-domain.example.com/ask:what%20is%202%2B2%3F" \
  -H "x-api-key: YOUR_PROXY_SECRET"

# 3. JSON API (for custom Web UIs or bots)
curl -fsS -X POST "https://your-domain.example.com/api/ask" \
  -H "x-api-key: YOUR_PROXY_SECRET" \
  -H "Content-Type: application/json" \
  -d '{"prompt":"Draft a short status update"}'

# 4. Reset hung or context-full tmux session
curl -fsS -X POST "https://your-domain.example.com/reset" \
  -H "x-api-key: YOUR_PROXY_SECRET"

# 5. Public health check
curl -fsS "https://your-domain.example.com/health"
```

---

## Running Tests

```bash
pip install -r requirements.txt pytest httpx
python -m pytest -v
```

---

## Security Notes

- Always generate a high-entropy `PROXY_SECRET` (`secrets.token_urlsafe(32)`) and never commit `.env`.
- Keep Uvicorn bound to `127.0.0.1:8000` behind TLS (Caddy) so `x-api-key` headers are never sent over plain HTTP.
- `agy` runs inside `/tmp/agy-sandbox` by default to keep it isolated from your home directory and project files.
- See [SECURITY.md](SECURITY.md) for reporting vulnerabilities.

---

## Contributing & License

Contributions are welcome! Please read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request.

Licensed under the [MIT License](LICENSE).
