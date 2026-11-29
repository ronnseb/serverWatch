import asyncio
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import uvicorn

import main
import run_server


class NetworkBoundaryTests(unittest.TestCase):
    def request(self, path, client=("192.0.2.10", 12345)):
        async def send():
            transport = httpx.ASGITransport(app=main.app, client=client)
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://serverwatch.test",
            ) as api_client:
                return await api_client.get(path)

        return asyncio.run(send())

    def test_api_does_not_require_tailscale_identity_or_management_token(self):
        with patch.dict(os.environ, {"SERVERWATCH_ENV": "production"}, clear=True):
            with (
                patch.object(main.psutil, "cpu_percent", return_value=10),
                patch.object(
                    main.psutil,
                    "virtual_memory",
                    return_value=SimpleNamespace(percent=20),
                ),
                patch.object(
                    main.psutil,
                    "disk_usage",
                    return_value=SimpleNamespace(percent=30),
                ),
                patch.object(main.psutil, "boot_time", return_value=1),
            ):
                response = self.request("/metrics")

        self.assertEqual(response.status_code, 200)

    def test_tailscale_device_endpoint_is_not_registered(self):
        paths = {
            getattr(route, "path", "")
            for route in main.app.routes
        }

        self.assertNotIn("/tailscale/devices", paths)

    def test_development_launcher_is_loopback_only(self):
        with patch.dict(
            os.environ,
            {"SERVERWATCH_ENV": "development"},
            clear=True,
        ):
            settings = run_server.server_settings()

        self.assertEqual(settings["host"], "127.0.0.1")

    def test_development_launcher_rejects_non_loopback_bind(self):
        with patch.dict(
            os.environ,
            {
                "SERVERWATCH_ENV": "development",
                "SERVERWATCH_BIND_HOST": "192.0.2.10",
            },
            clear=True,
        ):
            with self.assertRaises(ValueError):
                run_server.server_settings()

    def test_production_launcher_rejects_non_tailnet_bind(self):
        for address in ("0.0.0.0", "127.0.0.1", "192.0.2.10"):
            with self.subTest(address=address), patch.dict(
                os.environ,
                {
                    "SERVERWATCH_ENV": "production",
                    "SERVERWATCH_BIND_HOST": address,
                },
                clear=True,
            ):
                with self.assertRaises(ValueError):
                    run_server.server_settings()

    def test_production_launcher_accepts_tailnet_ipv4_and_ipv6(self):
        for address in ("100.64.0.10", "fd7a:115c:a1e0::10"):
            with self.subTest(address=address), patch.dict(
                os.environ,
                {
                    "SERVERWATCH_ENV": "production",
                    "SERVERWATCH_BIND_HOST": address,
                },
                clear=True,
            ):
                self.assertEqual(run_server.server_settings()["host"], address)

    def test_launcher_disables_proxy_header_trust(self):
        settings = {
            "environment": "production",
            "host": "100.64.0.10",
            "port": 8000,
        }
        with (
            patch.object(run_server, "load_dotenv"),
            patch.object(run_server, "server_settings", return_value=settings),
            patch.object(uvicorn, "run") as start_server,
        ):
            run_server.main()

        start_server.assert_called_once_with(
            "main:app",
            host="100.64.0.10",
            port=8000,
            reload=False,
            proxy_headers=False,
            forwarded_allow_ips="",
        )

    def test_invalid_cors_origins_fail_configuration(self):
        with patch.dict(
            os.environ,
            {
                "SERVERWATCH_ENV": "production",
                "SERVERWATCH_CORS_ORIGINS": "*",
            },
            clear=True,
        ):
            with self.assertRaises(RuntimeError):
                main._configured_cors_origins()


if __name__ == "__main__":
    unittest.main()
