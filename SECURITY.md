# Security Policy

## Reporting a Vulnerability

If you discover a security vulnerability in `agy-bridge`, please **do not** open a public GitHub issue.

Instead, report it privately via GitHub Security Advisories (the **Security** tab -> **Report a vulnerability**) or contact the maintainer directly. Please include:

- A clear description of the vulnerability and its impact
- Steps to reproduce or a proof of concept
- Any suggested remediation if known

You can expect an initial response within 72 hours.

## Deployment Security Best Practices

- **Strong API key:** Always generate `PROXY_SECRET` with at least 32 bytes of randomness (e.g., `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'`).
- **HTTPS only:** Never expose port `8000` directly to the public internet. Bind Uvicorn to `127.0.0.1:8000` behind a TLS-terminating reverse proxy such as Caddy.
- **Sandbox isolation:** Run the `agy` `tmux` session in an isolated directory (`/tmp/agy-sandbox`) under a non-root user account.
- **Keep `.env` private:** Ensure `.env` has restrictive permissions (`chmod 600 .env`) and is never committed to version control.
