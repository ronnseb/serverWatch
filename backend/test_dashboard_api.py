import socket
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import HTTPException

import main


class DashboardApiTests(unittest.TestCase):
    def test_ai_container_snapshot_uses_docker_list_without_inspection_or_stats(self):
        container = SimpleNamespace(
            id="container-full-id",
            short_id="container",
            name="worker",
            status="running",
            attrs={
                "Id": "container-full-id",
                "Names": ["/worker"],
                "Image": "worker:2",
                "State": "running",
                "Status": "Up 3 minutes",
            },
            reload=Mock(side_effect=AssertionError("Inspection is not needed.")),
            stats=Mock(side_effect=AssertionError("Stats are not needed.")),
        )
        client = SimpleNamespace(
            containers=SimpleNamespace(list=Mock(return_value=[container])),
            close=Mock(),
        )

        with patch.object(main.docker, "from_env", return_value=client):
            result = main.get_containers(include_stats=False)

        self.assertEqual(result[0]["name"], "worker")
        self.assertEqual(result[0]["image"], "worker:2")
        self.assertEqual(result[0]["status"], "running")
        self.assertIsNone(result[0]["health_status"])
        client.containers.list.assert_called_once_with(all=True)
        container.reload.assert_not_called()
        container.stats.assert_not_called()

    def test_container_history_collector_uses_read_only_docker_snapshot(self):
        snapshot = [{"full_id": "container-id", "name": "worker"}]
        with (
            patch.object(main, "get_containers", return_value=snapshot) as get_containers,
            patch.object(main, "insert_container_metrics") as insert_metrics,
        ):
            main.collect_and_store_container_metrics()

        get_containers.assert_called_once_with(include_stats=True)
        insert_metrics.assert_called_once_with(snapshot)

    def test_container_list_uses_existing_stats_sample_for_memory_and_network(self):
        stats = {
            "memory_stats": {"usage": 4096, "limit": 8192},
            "networks": {
                "eth0": {"rx_bytes": 100, "tx_bytes": 200},
                "eth1": {"rx_bytes": 30, "tx_bytes": 40},
            },
        }
        container = SimpleNamespace(
            id="container-full-id",
            short_id="container",
            name="worker",
            attrs={
                "Id": "container-full-id",
                "Name": "/worker",
                "Config": {"Image": "worker:2"},
                "HostConfig": {"Memory": 8192},
                "State": {"Status": "running"},
            },
            reload=lambda: None,
            stats=Mock(return_value=stats),
        )
        stopped_container = SimpleNamespace(
            id="stopped-id",
            short_id="stopped",
            name="stopped",
            attrs={
                "Id": "stopped-id",
                "Name": "/stopped",
                "Config": {"Image": "worker"},
                "State": {"Status": "exited", "ExitCode": 137},
            },
            reload=lambda: None,
            stats=Mock(),
        )
        list_containers = Mock(return_value=[container, stopped_container])
        client = SimpleNamespace(
            containers=SimpleNamespace(list=list_containers),
            close=lambda: None,
        )

        with patch.object(main.docker, "from_env", return_value=client):
            result = main.get_containers()

        list_containers.assert_called_once_with(all=True)
        self.assertEqual([item["status"] for item in result], ["running", "exited"])
        self.assertEqual(result[0]["memory_usage_bytes"], 4096)
        self.assertEqual(result[0]["memory_limit_bytes"], 8192)
        self.assertEqual(result[0]["network_received_bytes"], 130)
        self.assertEqual(result[0]["network_transmitted_bytes"], 240)
        container.stats.assert_called_once_with(stream=False)
        stopped_container.stats.assert_not_called()

    def test_container_details_returns_inspect_data_without_container_config(self):
        container = SimpleNamespace(
            id="container-full-id",
            name="worker",
            status="running",
            attrs={
                "Id": "container-full-id",
                "Name": "/worker",
                "Created": "2025-01-01T00:00:00Z",
                "Config": {
                    "Image": "registry.example:5000/worker:2.1@sha256:abc123",
                    "Env": ["TOKEN=must-not-be-returned"],
                    "Healthcheck": {
                        "Test": ["CMD", "secret-check"],
                        "Interval": 5_000_000_000,
                        "Timeout": 1_000_000_000,
                        "Retries": 3,
                    },
                },
                "State": {
                    "Status": "running",
                    "StartedAt": "2025-01-01T00:01:00Z",
                    "FinishedAt": "0001-01-01T00:00:00Z",
                    "ExitCode": 0,
                    "Health": {
                        "Status": "healthy",
                        "Log": [{
                            "Start": "2025-01-01T00:02:00Z",
                            "End": "2025-01-01T00:02:01Z",
                            "ExitCode": 0,
                            "Output": "secret-output",
                        }],
                    },
                },
                "HostConfig": {"NetworkMode": "bridge"},
                "NetworkSettings": {
                    "Networks": {
                        "private": {"IPAddress": "10.0.0.2", "Gateway": "10.0.0.1"},
                    },
                    "Ports": {
                        "8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8080"}],
                    },
                },
                "Mounts": [{
                    "Type": "bind",
                    "Source": "/srv/worker",
                    "Destination": "/data",
                    "RW": True,
                    "Mode": "rw",
                }],
                "RestartCount": 2,
                "SizeRw": 2048,
            },
            reload=lambda: None,
        )
        client = SimpleNamespace(
            containers=SimpleNamespace(get=lambda container_id: container),
            close=lambda: None,
        )
        with (
            patch.object(main.docker, "from_env", return_value=client),
            patch.object(main, "get_docker_events", return_value=[{
                "timestamp": 1735689660,
                "event_type": "start",
                "container_id": "container-full-id",
            }]),
            patch.object(
                main,
                "get_docker_event_collection_state",
                return_value={"collection_started_at": 1735689600},
            ),
        ):
            result = main.get_container_details("container-full-id")

        self.assertEqual(result["image_name"], "registry.example:5000/worker")
        self.assertEqual(result["image_tag"], "2.1")
        self.assertEqual(result["image_digest"], "sha256:abc123")
        self.assertEqual(result["health_status"], "healthy")
        self.assertEqual(
            result["health_check"]["recent_checks"],
            [{
                "started_at": "2025-01-01T00:02:00Z",
                "completed_at": "2025-01-01T00:02:01Z",
                "exit_code": 0,
            }],
        )
        self.assertEqual(result["network"]["ip_address"], "10.0.0.2")
        self.assertEqual(result["network"]["published_ports"][0]["host_port"], "8080")
        self.assertEqual(result["mounts"][0]["source"], "/srv/worker")
        self.assertEqual(result["events"][0]["event_type"], "start")
        self.assertNotIn("TOKEN", repr(result))
        self.assertNotIn("secret-check", repr(result))
        self.assertNotIn("secret-output", repr(result))

    def test_container_details_marks_missing_health_as_not_configured(self):
        container = SimpleNamespace(
            id="stopped-id",
            name="stopped",
            status="exited",
            attrs={
                "Id": "stopped-id",
                "Name": "/stopped",
                "Config": {"Image": "worker"},
                "State": {
                    "Status": "exited",
                    "ExitCode": 137,
                    "StartedAt": "2025-01-01T00:00:00Z",
                    "FinishedAt": "2025-01-01T00:10:00Z",
                },
                "NetworkSettings": {"Networks": {}, "Ports": {}},
                "Mounts": [],
            },
            reload=lambda: None,
        )
        client = SimpleNamespace(
            containers=SimpleNamespace(get=lambda container_id: container),
            close=lambda: None,
        )
        with (
            patch.object(main.docker, "from_env", return_value=client),
            patch.object(main, "get_docker_events", return_value=[]),
            patch.object(
                main,
                "get_docker_event_collection_state",
                return_value={"collection_started_at": None},
            ),
        ):
            result = main.get_container_details("stopped-id")

        self.assertEqual(result["status"], "exited")
        self.assertEqual(result["exit_code"], 137)
        self.assertIsNone(result["health_status"])
        self.assertFalse(result["health_check"]["configured"])
        self.assertEqual(result["network"]["published_ports"], [])
        self.assertEqual(result["mounts"], [])

    def test_container_details_returns_not_found_when_container_disappears(self):
        client = SimpleNamespace(
            containers=SimpleNamespace(
                get=lambda container_id: (_ for _ in ()).throw(main.docker.errors.NotFound("gone")),
            ),
            close=lambda: None,
        )
        with patch.object(main.docker, "from_env", return_value=client):
            with self.assertRaises(HTTPException) as error:
                main.get_container_details("gone")

        self.assertEqual(error.exception.status_code, 404)

    def test_container_details_returns_service_unavailable_when_docker_is_offline(self):
        with patch.object(
            main.docker,
            "from_env",
            side_effect=main.docker.errors.DockerException("offline"),
        ):
            with self.assertRaises(HTTPException) as error:
                main.get_container_details("container-id")

        self.assertEqual(error.exception.status_code, 503)

    def test_memory_hardware_parser_reports_only_detected_values(self):
        memory_type, speed = main.hardware_info._parse_memory_info(
            "Handle 0x0010, DMI type 17\n"
            "Memory Device\n"
            "    Type: DDR4\n"
            "    Speed: 2666 MT/s\n"
            "    Configured Memory Speed: 2400 MT/s\n"
            "Handle 0x0011, DMI type 17\n"
            "Memory Device\n"
            "    Type: DDR4\n"
            "    Speed: 2666 MT/s\n"
            "    Configured Memory Speed: 2400 MT/s\n"
        )

        self.assertEqual(memory_type, "DDR4")
        self.assertEqual(speed, "2400 MT/s")

    def test_hardware_endpoint_adds_only_available_temperature(self):
        hardware = {
            "cpu": {"model": "Example CPU"},
            "ram": {"total_bytes": 1024},
            "disks": [],
        }
        with (
            patch.object(main.hardware_info, "collect_hardware_info", return_value=hardware),
            patch.object(main, "get_cpu_temperature", return_value=48.5),
        ):
            result = main.get_hardware()

        self.assertEqual(result["cpu"]["model"], "Example CPU")
        self.assertEqual(result["cpu"]["temperature_c"], 48.5)
        self.assertEqual(result["ram"]["total_bytes"], 1024)

    def test_network_endpoint_adds_ipv4_and_ipv6_addresses(self):
        snapshot = {
            "interfaces": [{
                "name": "eth0",
                "status": "up",
                "download_bytes_per_second": 100,
                "upload_bytes_per_second": 20,
            }],
            "total_bytes_downloaded": 1000,
            "total_bytes_uploaded": 200,
        }
        addresses = {
            "eth0": [
                SimpleNamespace(family=socket.AF_INET, address="192.0.2.2"),
                SimpleNamespace(family=socket.AF_INET6, address="2001:db8::2"),
                SimpleNamespace(family=socket.AF_PACKET, address="00:00"),
            ],
        }
        with (
            patch.object(
                main.network_monitor,
                "collect_network_snapshot",
                return_value=snapshot,
            ),
            patch.object(main.psutil, "net_if_addrs", return_value=addresses),
        ):
            result = main.get_network()

        self.assertEqual(
            result["interfaces"][0]["ip_addresses"],
            ["192.0.2.2", "2001:db8::2"],
        )
        self.assertEqual(result["total_bytes_downloaded"], 1000)

if __name__ == "__main__":
    unittest.main()
