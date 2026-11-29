import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import docker_event_collector
import hardware_info
import main
import network_monitor


class HardwareInfoTests(unittest.TestCase):
    def test_cpuinfo_distinguishes_physical_and_logical_cores(self):
        cpuinfo = """
processor : 0
model name : Example CPU
physical id : 0
core id : 0

processor : 1
model name : Example CPU
physical id : 0
core id : 0

processor : 2
model name : Example CPU
physical id : 0
core id : 1
"""
        model, physical, logical = hardware_info._parse_cpuinfo(cpuinfo)

        self.assertEqual(model, "Example CPU")
        self.assertEqual(physical, 2)
        self.assertEqual(logical, 3)

    def test_unavailable_hardware_fields_are_returned_as_unavailable(self):
        with (
            patch.object(hardware_info, "_static_cpu_info", return_value={
                "model": None,
                "physical_cores": None,
                "logical_cores": None,
                "architecture": None,
            }),
            patch.object(hardware_info.psutil, "virtual_memory", return_value=SimpleNamespace(
                total=0, used=0, available=0, percent=0
            )),
            patch.object(hardware_info.psutil, "cpu_percent", return_value=None),
            patch.object(hardware_info.psutil, "cpu_freq", return_value=None),
            patch.object(hardware_info.psutil, "disk_partitions", return_value=[]),
        ):
            result = hardware_info.collect_hardware_info()

        self.assertIsNone(result["cpu"]["model"])
        self.assertIsNone(result["cpu"]["physical_cores"])
        self.assertIsNone(result["cpu"]["usage_percent"])
        self.assertEqual(result["disks"], [])


class NetworkMonitorTests(unittest.TestCase):
    def setUp(self):
        with network_monitor._counter_lock:
            network_monitor._previous_counters.clear()

    def tearDown(self):
        with network_monitor._counter_lock:
            network_monitor._previous_counters.clear()

    def test_counter_reset_invalidates_only_reset_direction(self):
        first = {
            "eth0": SimpleNamespace(bytes_recv=1000, bytes_sent=2000),
        }
        second = {
            "eth0": SimpleNamespace(bytes_recv=50, bytes_sent=2600),
        }
        with (
            patch.object(
                network_monitor.psutil,
                "net_io_counters",
                side_effect=[
                    first,
                    SimpleNamespace(bytes_recv=1000, bytes_sent=2000),
                    second,
                    SimpleNamespace(bytes_recv=50, bytes_sent=2600),
                ],
            ),
            patch.object(
                network_monitor.psutil,
                "net_if_stats",
                return_value={"eth0": SimpleNamespace(isup=True)},
            ),
            patch.object(network_monitor.time, "monotonic", side_effect=[10.0, 12.0]),
        ):
            initial = network_monitor.collect_network_snapshot()
            current = network_monitor.collect_network_snapshot()

        self.assertIsNone(initial["interfaces"][0]["download_bytes_per_second"])
        self.assertIsNone(current["interfaces"][0]["download_bytes_per_second"])
        self.assertEqual(current["interfaces"][0]["upload_bytes_per_second"], 300)
        self.assertEqual(current["interfaces"][0]["status"], "up")

    def test_history_does_not_calculate_speed_across_counter_reset(self):
        result = network_monitor.build_network_history([
            {"timestamp": 1, "net_bytes_recv": 100, "net_bytes_sent": 100},
            {"timestamp": 2, "net_bytes_recv": 200, "net_bytes_sent": 50},
        ])

        self.assertEqual(result[1]["download_bytes_per_second"], 100)
        self.assertIsNone(result[1]["upload_bytes_per_second"])


class ContainerMonitoringTests(unittest.TestCase):
    def test_stopped_container_reports_exit_data_without_requesting_stats(self):
        class FakeContainer:
            id = "full-container-id"
            short_id = "full-contai"
            name = "worker"
            status = "exited"
            attrs = {}

            def reload(self):
                self.attrs = {
                    "Id": self.id,
                    "Name": "/worker",
                    "Config": {"Image": "worker:latest"},
                    "HostConfig": {"Memory": 0},
                    "RestartCount": 2,
                    "State": {
                        "Status": "exited",
                        "ExitCode": 137,
                        "StartedAt": "started",
                        "FinishedAt": "finished",
                    },
                }

            def stats(self, stream=False):
                raise AssertionError("Stopped containers must not be sampled.")

        class FakeContainers:
            @staticmethod
            def list(all=False):
                if not all:
                    raise AssertionError("Stopped containers must be included.")
                return [FakeContainer()]

        class FakeClient:
            containers = FakeContainers()

            @staticmethod
            def close():
                pass

        with patch.object(main.docker, "from_env", return_value=FakeClient()):
            result = main.get_containers()

        self.assertEqual(result[0]["status"], "exited")
        self.assertEqual(result[0]["exit_code"], 137)
        self.assertEqual(result[0]["restart_count"], 2)
        self.assertIsNone(result[0]["memory_limit_bytes"])
        self.assertFalse(result[0]["memory_limit_configured"])

    def test_container_routes_are_read_only(self):
        routes = [
            route
            for route in main.app.routes
            if getattr(route, "path", "").startswith("/containers")
            and getattr(route, "methods", None)
        ]

        self.assertTrue(routes)
        self.assertEqual(
            {method for route in routes for method in route.methods},
            {"GET"},
        )

    def test_event_attributes_exclude_arbitrary_container_labels(self):
        record = docker_event_collector._event_record({
            "Type": "container",
            "Action": "die",
            "time": 100,
            "Actor": {
                "ID": "container-id",
                "Attributes": {
                    "name": "worker",
                    "image": "worker:2",
                    "exitCode": "137",
                    "com.example.api-token": "do-not-store",
                },
            },
        })

        self.assertEqual(
            json.loads(record["actor_attributes_json"]),
            {"exitCode": "137", "image": "worker:2", "name": "worker"},
        )


if __name__ == "__main__":
    unittest.main()
