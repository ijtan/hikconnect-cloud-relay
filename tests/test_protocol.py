"""Offline tests for the small VTM/H.264 protocol boundary."""

from __future__ import annotations

import importlib
from pathlib import Path
import queue
import threading
from unittest.mock import Mock, patch
import sys
import types
import unittest


ROOT = Path(__file__).resolve().parents[1]
PACKAGE_NAME = "hikconnect_cloud_relay_test"
package = types.ModuleType(PACKAGE_NAME)
package.__path__ = [str(ROOT / "custom_components" / "hikconnect_cloud_relay")]
sys.modules[PACKAGE_NAME] = package

vtm = importlib.import_module(f"{PACKAGE_NAME}.vtm")
relay = importlib.import_module(f"{PACKAGE_NAME}.relay")
rtsp = importlib.import_module(f"{PACKAGE_NAME}.rtsp")
cloud = importlib.import_module(f"{PACKAGE_NAME}.cloud")


class ProtocolTests(unittest.TestCase):
    def test_rtp_payload_and_timestamp(self) -> None:
        packet = bytes.fromhex("8060000100000e1001020304") + b"payload"
        self.assertEqual(vtm.rtp_payload(packet), b"payload")
        self.assertEqual(vtm.rtp_timestamp(packet), 3600)

    def test_vtm_keepalive_runs_independently_of_packet_reads(self) -> None:
        client = vtm.VtmStreamClient("ysproto://stream.example.test:8554/live")
        client.stream_session = "session"
        stop_event = Mock()
        stop_event.wait.side_effect = [False, True]
        with patch.object(client, "_send") as send:
            client._keepalive_loop(stop_event)
        send.assert_called_once_with(
            vtm._keepalive_request("session"), vtm.MESSAGE, vtm.KEEPALIVE_REQ
        )

    def test_vtm_startup_has_a_total_deadline(self) -> None:
        client = vtm.VtmStreamClient(
            "ysproto://stream.example.test:8554/live",
            startup_timeout=30.0,
        )
        with (
            patch.object(vtm.time, "monotonic", side_effect=[0.0, 31.0]),
            patch.object(client, "connect") as connect,
        ):
            with self.assertRaisesRegex(vtm.VtmError, "after 30.0s"):
                client.start()
        connect.assert_not_called()

    def test_h264_single_and_stap_a(self) -> None:
        depacketizer = relay.H264Depacketizer()
        self.assertEqual(list(depacketizer.feed(b"\x65abc")), [b"\x65abc"])
        stap = b"\x78\x00\x02\x67\x01\x00\x02\x68\x02"
        self.assertEqual(list(depacketizer.feed(stap)), [b"\x67\x01", b"\x68\x02"])

    def test_h264_fu_a(self) -> None:
        depacketizer = relay.H264Depacketizer()
        self.assertEqual(list(depacketizer.feed(b"\x7c\x85first")), [])
        self.assertEqual(list(depacketizer.feed(b"\x7c\x45last")), [b"\x65firstlast"])

    def test_linked_filter_does_not_use_shared_vtm_host(self) -> None:
        inactive = cloud.HikChannel(
            serial="station",
            channel=10,
            name="station",
            signal_status=0,
            related_ipc=False,
            stream_biz_url="biz=1",
            vtm_host="shared.example",
            vtm_port=8554,
            raw={},
        )
        active = cloud.HikChannel(
            serial="station",
            channel=1,
            name="OUTDOOR STATION",
            signal_status=1,
            related_ipc=True,
            stream_biz_url="biz=1",
            vtm_host="shared.example",
            vtm_port=8554,
            raw={},
        )
        self.assertFalse(inactive.linked)
        self.assertTrue(active.linked)

    def test_cloud_status_preserves_unreported_storage_health(self) -> None:
        client = cloud.HikConnectClient("user", "password")
        client._call = lambda *_args, **_kwargs: {
            "deviceInfos": [
                {
                    "deviceSerial": "station",
                    "deviceType": "DS-KH6320Y-WTPE2",
                    "version": "V2.2.18",
                    "status": 1,
                }
            ],
            "connectionInfos": {"station": {"localIp": "192.0.2.10"}},
            "statusInfos": {
                "station": {
                    "globalStatus": 1,
                    "diskNum": 1,
                    "optionals": {
                        "diskCapacity": "32,-1,-1",
                        "diskHealth": "-1,-1,-1",
                    },
                }
            },
            "wifiInfos": {"station": {"netType": "wireless", "signal": 87}},
            "page": {"hasNext": False},
        }
        try:
            status = client.get_device_status("station")
        finally:
            client.close()

        self.assertTrue(status["online"])
        self.assertEqual(status["wifi_signal"], 87)
        self.assertEqual(status["storage_capacity_gb"], 32)
        self.assertEqual(status["storage_health"], "unknown")

    def test_call_status_maps_supported_cloud_values(self) -> None:
        client = cloud.HikConnectClient("user", "password")
        client._call = lambda *_args, **_kwargs: {
            "meta": {"code": 200},
            "data": '{"callStatus":2}',
        }
        try:
            self.assertEqual(client.get_call_status("station"), "ringing")
        finally:
            client.close()

    def test_device_time_uses_only_isapi_get(self) -> None:
        client = cloud.HikConnectClient("user", "password")
        client.session_id = "session"
        calls = []

        def fake_call(method, path, *, data=None):
            calls.append((method, path, data))
            return {
                "data": (
                    "<Time><timeMode>NTP</timeMode><localTime>"
                    "2026-10-01T08:18:01+01:00</localTime>"
                    "<timeZone>UTC+01:00</timeZone></Time>"
                )
            }

        client._call = fake_call
        try:
            time_data = client.get_device_time("station")
        finally:
            client.close()

        self.assertEqual(time_data["timeMode"], "NTP")
        self.assertEqual(time_data["localTime"], "2026-10-01T08:18:01+01:00")
        self.assertEqual(calls[0][0:2], ("POST", "/api/device/isapi"))
        self.assertTrue(calls[0][2]["transmissionData"].startswith("GET "))

    def test_cloud_retry_refreshes_isapi_form_session_id(self) -> None:
        client = cloud.HikConnectClient("user", "password")
        client.session_id = "stale"
        calls = []

        def fake_raw(method, path, *, data=None):
            calls.append(data)
            return {"meta": {"code": 401}} if len(calls) == 1 else {"meta": {"code": 200}}

        client._raw = fake_raw
        client.login = lambda: setattr(client, "session_id", "fresh")
        try:
            client._call("POST", "/api/device/isapi", data={"sessionId": "stale"})
        finally:
            client.close()

        self.assertEqual(calls, [{"sessionId": "stale"}, {"sessionId": "fresh"}])

    def test_chunk_buffer_drops_oldest_data_for_slow_clients(self) -> None:
        buffer = relay.ChunkBuffer(max_chunks=2)
        client = buffer.subscribe()
        try:
            buffer.publish(b"one")
            buffer.publish(b"two")
            buffer.publish(b"three")
            self.assertEqual(client.get_nowait(), b"two")
            self.assertEqual(client.get_nowait(), b"three")
            with self.assertRaises(queue.Empty):
                client.get_nowait()
        finally:
            buffer.unsubscribe(client)

    def test_ffmpeg_mpegts_output_repeats_h264_headers(self) -> None:
        cloud_relay = relay.CloudRelay(
            username="user",
            password="password",
            api_host="https://api.example.test",
            serial="station",
            channel=1,
            stream_type=1,
            fps=0,
            jpeg_quality=5,
        )
        process = types.SimpleNamespace(
            stdin=None,
            stdout=None,
            poll=lambda: 0,
        )
        with patch.object(relay.shutil, "which", return_value="ffmpeg"), patch.object(
            relay.subprocess, "Popen", return_value=process
        ) as popen:
            _, output = cloud_relay._start_ffmpeg()
            try:
                command = popen.call_args.args[0]
                self.assertIn("repeat-headers=1", command)
                self.assertIn("expr:gte(t,n_forced*2)", command)
                self.assertIn("50", command)
                self.assertIn("+resend_headers+pat_pmt_at_frames", command)
            finally:
                output.close()

    def test_rtsp_copy_command_does_not_encode(self) -> None:
        command = rtsp.build_rtsp_copy_command(
            "/usr/bin/ffmpeg", "rtsp://127.0.0.1:8554/hikconnect/test"
        )
        self.assertIn("-c:v", command)
        self.assertIn("copy", command)
        self.assertIn("-rtsp_transport", command)
        self.assertIn("tcp", command)
        self.assertIn("-xerror", command)
        self.assertIn("-rw_timeout", command)
        self.assertIn("10000000", command)
        self.assertNotIn("libx264", command)
        self.assertNotIn("-vf", command)
        self.assertNotIn("mpegts", command)

    def test_rtsp_path_readiness_uses_describe(self) -> None:
        class FakeSocket:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def sendall(self, _data):
                return None

            def recv(self, _size):
                return b"RTSP/1.0 200 OK\r\nCSeq: 1\r\n\r\n"

        with patch.object(rtsp.socket, "create_connection", return_value=FakeSocket()):
            self.assertTrue(
                rtsp.rtsp_path_is_ready("rtsp://127.0.0.1:8554/hikconnect/test")
            )

    def test_rtsp_watchdog_terminates_child_when_path_disappears(self) -> None:
        publisher = rtsp.RtspCopyPublisher(
            "rtsp://127.0.0.1:8554/hikconnect/test"
        )
        process = Mock()
        process.poll.return_value = None
        with (
            patch.object(rtsp, "_RTSP_PROBE_GRACE_PERIOD", 0.0),
            patch.object(rtsp, "_RTSP_PROBE_INTERVAL", 0.0),
            patch.object(rtsp, "rtsp_path_is_ready", return_value=False),
            patch.object(publisher, "_terminate_process") as terminate,
        ):
            publisher._first_input_at = 0.0
            publisher._set_status("streaming")
            publisher._watch_process(process)
        terminate.assert_called_once_with(process)
        self.assertEqual(publisher.status, "error")

    def test_rtsp_url_validation_rejects_credentials(self) -> None:
        self.assertEqual(
            rtsp.validate_rtsp_publish_url(" rtsp://127.0.0.1:8554/hikconnect/test "),
            "rtsp://127.0.0.1:8554/hikconnect/test",
        )
        with self.assertRaises(ValueError):
            rtsp.validate_rtsp_publish_url("rtsp://user:pass@127.0.0.1:8554/test")

    def test_rtsp_path_is_derived_from_device_identity(self) -> None:
        self.assertEqual(
            rtsp.default_rtsp_publish_url("test-device", 1),
            "rtsp://127.0.0.1:8554/hikconnect/test-device_1",
        )
        self.assertEqual(
            rtsp.rtsp_reader_url("192.168.4.52", "test-device", 1),
            "rtsp://192.168.4.52:8554/hikconnect/test-device_1",
        )
        self.assertTrue(rtsp.uses_managed_local_server("rtsp://127.0.0.1:8554/test"))
        self.assertFalse(rtsp.uses_managed_local_server("rtsp://192.168.4.52:8554/test"))

    def test_rtsp_mode_disables_legacy_transcode(self) -> None:
        cloud_relay = relay.CloudRelay(
            username="user",
            password="password",
            api_host="https://api.example.test",
            serial="station",
            channel=1,
            stream_type=1,
            fps=0,
            jpeg_quality=5,
            output_mode="rtsp",
            rtsp_publish_url="rtsp://127.0.0.1:8554/hikconnect/station_1",
        )
        self.assertFalse(cloud_relay.legacy_outputs_enabled)
        self.assertTrue(cloud_relay.rtsp_enabled)

    def test_relay_reports_rtp_idle_time(self) -> None:
        cloud_relay = relay.CloudRelay(
            username="user",
            password="password",
            api_host="https://api.example.test",
            serial="station",
            channel=1,
            stream_type=1,
            fps=0,
            jpeg_quality=5,
        )
        with patch.object(relay.time, "monotonic", return_value=cloud_relay._started_at + 4):
            self.assertEqual(cloud_relay.stats()["rtp_idle_seconds"], 4)

    def test_media_idle_retries_immediately(self) -> None:
        self.assertEqual(relay._retry_delay_for_reason("media_idle", 120.0), 0.0)
        self.assertEqual(relay._retry_delay_for_reason("planned_renewal", 120.0), 0.0)
        self.assertEqual(relay._retry_delay_for_reason("login", 120.0), 120.0)

    def _run_relay_once(self, cloud_relay, stream) -> None:
        client = Mock()
        client.open_vtm_stream.return_value = stream
        with patch.object(relay, "HikConnectClient", return_value=client):
            cloud_relay._run_once()

    def test_quietly_closed_stream_is_reported_for_immediate_retry(self) -> None:
        cloud_relay = relay.CloudRelay(
            "user", "password", "https://api.example.test", "station", 1, 1, 0, 5,
            output_mode="rtsp",
        )
        stream = Mock()

        def packets():
            cloud_relay._set_disconnect_reason("planned_renewal")
            return iter(())

        stream.iter_packets.side_effect = packets
        with self.assertRaisesRegex(RuntimeError, "VTM stream ended"):
            self._run_relay_once(cloud_relay, stream)
        self.assertEqual(cloud_relay._get_disconnect_reason(), "planned_renewal")

    def test_slow_status_poll_does_not_block_renewal(self) -> None:
        cloud_relay = relay.CloudRelay(
            "user", "password", "https://api.example.test", "station", 1, 1, 0, 5,
            output_mode="rtsp",
        )
        polling, release, renewed = threading.Event(), threading.Event(), threading.Event()
        old_client = Mock()

        def slow_poll(_serial):
            polling.set()
            release.wait(5)
            return "idle"

        old_client.get_call_status.side_effect = slow_poll
        cloud_relay._cloud_client = old_client
        poll = threading.Thread(target=cloud_relay.call_status, daemon=True)
        poll.start()
        self.assertTrue(polling.wait(2))
        stream = Mock()
        stream.iter_packets.return_value = iter(())

        def renew():
            with self.assertRaises(RuntimeError):
                self._run_relay_once(cloud_relay, stream)
            renewed.set()

        renewal = threading.Thread(target=renew, daemon=True)
        renewal.start()
        self.assertTrue(renewed.wait(2))
        release.set()
        poll.join(2)
        renewal.join(2)

    def test_session_is_renewed_before_cloud_expiry(self) -> None:
        for received, age, expected_reason in [
            (True, relay._SESSION_RENEWAL_SECONDS - 1, None),
            (True, relay._SESSION_RENEWAL_SECONDS, "planned_renewal"),
        ]:
            with self.subTest(age=age):
                cloud_relay = relay.CloudRelay(
                    "user", "password", "https://api.example.test", "station", 1, 1, 0, 5
                )
                stream, stop, received_rtp = Mock(), Mock(), threading.Event()
                stop.wait.side_effect = [False, True]
                received_rtp.set()
                cloud_relay._last_rtp_at = 100.0 + age
                with patch.object(
                    relay.time, "monotonic", side_effect=[100.0] + [100.0 + age] * 5
                ):
                    cloud_relay._watch_media_idle(stream, stop, received_rtp)
                self.assertEqual(cloud_relay._get_disconnect_reason(), expected_reason)
                self.assertEqual(stream.close.call_count, int(expected_reason is not None))

    def test_media_watchdog_distinguishes_expiry_from_cold_start(self) -> None:
        for received, idle, expected_reason in [
            (True, 9.0, None),
            (True, 10.0, "media_idle"),
            (False, 15.0, None),
            (False, 20.0, "waiting_for_rtp"),
        ]:
            with self.subTest(received=received, idle=idle):
                cloud_relay = relay.CloudRelay(
                    "user", "password", "https://api.example.test", "station", 1, 1, 0, 5
                )
                stream, stop = Mock(), Mock()
                stop.wait.side_effect = [False, True]
                received_rtp = threading.Event()
                if received:
                    received_rtp.set()
                with patch.object(
                    relay.time, "monotonic", return_value=cloud_relay._last_rtp_at + idle
                ):
                    cloud_relay._watch_media_idle(stream, stop, received_rtp)
                self.assertEqual(cloud_relay._get_disconnect_reason(), expected_reason)
                self.assertEqual(stream.close.call_count, int(expected_reason is not None))
                if expected_reason == "waiting_for_rtp":
                    self.assertEqual(relay._retry_delay_for_reason(expected_reason, 4.0), 4.0)

    def test_rtsp_health_requires_publisher_ready(self) -> None:
        cloud_relay = relay.CloudRelay(
            username="user",
            password="password",
            api_host="https://api.example.test",
            serial="station",
            channel=1,
            stream_type=1,
            fps=0,
            jpeg_quality=5,
            output_mode="rtsp",
            rtsp_publish_url="rtsp://127.0.0.1:8554/hikconnect/station_1",
        )
        cloud_relay._set_state("streaming")
        self.assertFalse(cloud_relay.healthy)
        assert cloud_relay._rtsp is not None
        cloud_relay._rtsp._set_status("streaming")
        self.assertTrue(cloud_relay.healthy)

    def test_copy_gate_waits_for_parameter_sets_and_idr(self) -> None:
        gate = rtsp.H264CopyGate()
        sps, pps, idr, pframe = b"\x67sps", b"\x68pps", b"\x65idr", b"\x41p"
        self.assertEqual(gate.feed([pframe]), [])
        self.assertEqual(gate.feed([sps, pps, pframe]), [])
        self.assertEqual(gate.feed([idr]), [sps, pps, idr])
        self.assertTrue(gate.ready)
        self.assertEqual(gate.feed([pframe]), [pframe])
        gate.reset(clear_parameter_sets=False)
        self.assertEqual(gate.feed([pframe]), [])
        self.assertEqual(gate.feed([idr]), [sps, pps, idr])

    def test_rtsp_queue_overflow_requires_resync(self) -> None:
        publisher = rtsp.RtspCopyPublisher(
            "rtsp://127.0.0.1:8554/hikconnect/test", max_queue_bytes=8
        )
        publisher.submit([b"\x67sps", b"\x68pps", b"\x65idr"])
        stats = publisher.stats()
        self.assertEqual(stats["dropped_chunks"], 1)
        self.assertEqual(stats["queued_bytes"], 0)

    def test_queued_keyframe_is_not_rtsp_readiness(self) -> None:
        publisher = rtsp.RtspCopyPublisher("rtsp://127.0.0.1:8554/test")
        publisher.submit([b"\x67sps", b"\x68pps", b"\x65idr"])
        self.assertEqual(publisher.status, "publishing")
        process = Mock()
        process.poll.return_value = None
        publisher._first_input_at = 100.0
        with (
            patch.object(rtsp.time, "monotonic", return_value=102.0),
            patch.object(rtsp, "rtsp_path_is_ready", return_value=True),
            patch.object(publisher._stop_event, "wait", return_value=True),
        ):
            publisher._watch_process(process)
        self.assertEqual(publisher.status, "streaming")
        self.assertEqual(publisher.stats()["startup_seconds"], 2.0)

    def test_rtsp_reset_signal_survives_forwarding(self) -> None:
        publisher = rtsp.RtspCopyPublisher("rtsp://127.0.0.1:8554/test")
        publisher._restart_event.set()
        publisher._forward_to_process(Mock())
        self.assertTrue(publisher._restart_event.is_set())

    def test_rtsp_resync_keeps_child_and_waits_for_keyframe(self) -> None:
        publisher = rtsp.RtspCopyPublisher("rtsp://127.0.0.1:8554/test")
        keyframe = [b"\x67sps", b"\x68pps", b"\x65idr"]
        publisher.submit(keyframe)
        queued = publisher._queue.bytes
        with patch.object(publisher, "_terminate_active_process") as terminate:
            publisher.resync()
            publisher.submit([b"\x41delta"])
            self.assertEqual(publisher._queue.bytes, queued)
            self.assertEqual(publisher.status, "waiting_for_keyframe")
            publisher.submit(keyframe)
        terminate.assert_not_called()
        self.assertFalse(publisher._restart_event.is_set())
        self.assertEqual(publisher._queue.bytes, queued * 2)

    def test_rtsp_resync_restarts_child_when_format_changes(self) -> None:
        publisher = rtsp.RtspCopyPublisher("rtsp://127.0.0.1:8554/test")
        publisher.submit([b"\x67sps", b"\x68pps", b"\x65idr"])
        publisher.resync()
        publisher.submit([b"\x67other", b"\x68pps", b"\x65idr"])
        self.assertTrue(publisher._restart_event.is_set())
        self.assertEqual(publisher._queue.bytes, 0)

    def test_rtsp_reset_interrupts_failure_backoff(self) -> None:
        publisher = rtsp.RtspCopyPublisher("rtsp://127.0.0.1:8554/test")
        waits = []

        def wait(delay):
            waits.append(delay)
            if len(waits) == 2:
                publisher.reset()
            elif len(waits) == 3:
                publisher._stop_event.set()

        with (
            patch.object(publisher, "_start_process", side_effect=OSError("unavailable")),
            patch.object(publisher._restart_event, "wait", side_effect=wait),
        ):
            publisher._run()
        self.assertEqual(waits, [2.0, 4.0, 2.0])

    def test_stable_publisher_resets_failure_backoff(self) -> None:
        publisher = rtsp.RtspCopyPublisher("rtsp://127.0.0.1:8554/test")
        waits = []
        runs = 0

        def forward(_process):
            nonlocal runs
            runs += 1
            if runs == 3:
                publisher._ready_at = 100.0

        def wait(delay):
            waits.append(delay)
            if len(waits) == 3:
                publisher._stop_event.set()

        with (
            patch.object(publisher, "_start_process", return_value=Mock()),
            patch.object(publisher, "_forward_to_process", side_effect=forward),
            patch.object(publisher, "_cleanup_process"),
            patch.object(rtsp.time, "monotonic", return_value=200.0),
            patch.object(publisher._restart_event, "wait", side_effect=wait),
        ):
            publisher._run()
        self.assertEqual(waits, [2.0, 4.0, 2.0])

    def test_publisher_cleanup_reaps_before_flushing_stdin(self) -> None:
        publisher = rtsp.RtspCopyPublisher("rtsp://127.0.0.1:8554/test")
        process = Mock()
        process.poll.return_value = None
        publisher._cleanup_process(process)
        calls = [call[0] for call in process.mock_calls]
        self.assertLess(calls.index("wait"), calls.index("stdin.close"))

    def test_cloud_backoff_resets_only_after_media_success(self) -> None:
        cloud_relay = relay.CloudRelay(
            "user", "password", "https://api.example.test", "station", 1, 1, 0, 5
        )
        waits = []
        attempt = 0

        def run_once():
            nonlocal attempt
            attempt += 1
            cloud_relay._set_disconnect_reason("login")
            if attempt == 3:
                cloud_relay._last_reconnect_phases["first_rtp"] = 1.0
                cloud_relay._set_disconnect_reason("streaming")
            if attempt == 4:
                cloud_relay._set_disconnect_reason("media_idle")
            raise OSError("closed")

        def wait(delay):
            waits.append(delay)
            return len(waits) == 5

        # All attempts take >60s, but only one actually received media.
        clock = iter(range(0, 100000, 100))
        with (
            patch.object(cloud_relay, "_run_once", side_effect=run_once),
            patch.object(cloud_relay.stop_event, "wait", side_effect=wait),
            patch.object(relay.time, "monotonic", side_effect=lambda: next(clock)),
        ):
            cloud_relay._run()
        self.assertEqual(waits, [2.0, 4.0, 2.0, 0.0, 4.0])


if __name__ == "__main__":
    unittest.main()
