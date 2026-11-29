"""Start ServerWatch with an explicit, environment-appropriate bind policy."""

import ipaddress
import os

from dotenv import load_dotenv

TAILSCALE_IPV4_NETWORK = ipaddress.ip_network("100.64.0.0/10")
TAILSCALE_IPV6_NETWORK = ipaddress.ip_network("fd7a:115c:a1e0::/48")


def is_tailscale_address(address):
    try:
        parsed_address = ipaddress.ip_address(address)
    except ValueError:
        return False

    network = (
        TAILSCALE_IPV4_NETWORK
        if parsed_address.version == 4
        else TAILSCALE_IPV6_NETWORK
    )
    return parsed_address in network


def server_settings():
    environment = os.environ.get("SERVERWATCH_ENV", "production").strip().lower()
    if environment not in {"development", "production"}:
        raise ValueError("SERVERWATCH_ENV must be development or production.")

    host = os.environ.get(
        "SERVERWATCH_BIND_HOST",
        "127.0.0.1" if environment == "development" else "",
    ).strip()
    if not host:
        raise ValueError(
            "Set SERVERWATCH_BIND_HOST to the server's Tailscale IP in production."
        )

    try:
        bind_address = ipaddress.ip_address(host)
    except ValueError as error:
        raise ValueError("SERVERWATCH_BIND_HOST must be an IP address.") from error

    if environment == "development":
        if not bind_address.is_loopback:
            raise ValueError("Development mode may bind only to a loopback address.")
    elif not is_tailscale_address(host):
        raise ValueError(
            "Production mode must bind directly to a Tailscale interface address."
        )

    try:
        port = int(os.environ.get("SERVERWATCH_PORT", "8000"))
    except ValueError as error:
        raise ValueError("SERVERWATCH_PORT must be an integer.") from error
    if not 1 <= port <= 65535:
        raise ValueError("SERVERWATCH_PORT must be between 1 and 65535.")

    return {
        "environment": environment,
        "host": host,
        "port": port,
    }


def main():
    load_dotenv()
    settings = server_settings()

    import uvicorn

    uvicorn.run(
        "main:app",
        host=settings["host"],
        port=settings["port"],
        reload=settings["environment"] == "development",
        proxy_headers=False,
        forwarded_allow_ips="",
    )


if __name__ == "__main__":
    main()
