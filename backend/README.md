# ServerWatch backend

The backend is a FastAPI application that reports host metrics, hardware and
network information, historical metrics, Docker container state, and Ollama
analysis. Docker monitoring is read-only.

## Configuration

Copy `.env.example` to `.env` and set values appropriate for the host. The
SQLite database path remains `/mnt/mirror/serverwatch/data/serverwatch.db`,
defined in `database.py`; it is not configured through this environment file.

`SERVERWATCH_CORS_ORIGINS` is a comma-separated list of browser origins allowed
to make cross-origin requests. CORS is a browser policy, not authentication or
an access-control boundary.

## Network access

The backend does not implement Tailscale identity verification, API login, or
bearer-token authentication. Network reachability is the access boundary:

- In production, `run_server.py` binds only to an IPv4 or IPv6 Tailscale
  interface address. Set `SERVERWATCH_BIND_HOST` to the address assigned to
  this host by Tailscale.
- In development, set `SERVERWATCH_ENV=development`; the launcher binds only
  to loopback (`127.0.0.1` by default), so VPN access is not required.
- Uvicorn proxy headers remain disabled. Do not put an untrusted proxy in front
  of the backend or rely on forwarded headers for client identity.

Start the backend through `python run_server.py` so the bind policy is
enforced. Launching `uvicorn main:app` directly bypasses that launcher check.

Binding to the Tailscale address does not configure or verify host firewall
rules, Tailscale ACLs, or public-interface exposure. On the production host,
configure its firewall and Tailscale ACLs to permit the backend port only to
intended tailnet clients and deny access from public interfaces. These host
settings must be verified separately; this repository change does not apply
them.

## Running locally

From this directory, install the project dependencies and start the launcher
with `SERVERWATCH_ENV=development`. The frontend development origin must be
included in `SERVERWATCH_CORS_ORIGINS` if it differs from the configured
example value.

## Tailscale device information

The backend does not provide a Tailscale device listing endpoint or query
Tailscale peer identity. Tailscale device-management support was removed; use
the Tailscale administration tools directly for that information.
