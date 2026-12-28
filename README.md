# Hik-Connect Cloud Relay

[![Open your Home Assistant instance and open this repository in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ijtan&repository=hikconnect-cloud-relay&category=integration)

A Home Assistant custom integration that turns live video from a Hik-Connect
intercom into a Home Assistant camera and a stream that other local services
can consume.

It is intended for installations where the Hik-Connect app can show live video
but local RTSP, ISAPI, or SDK access is unavailable or impractical. The
integration signs in with the Hik-Connect account, discovers the available
devices and linked channels, opens the cloud video route, and relays the video
to Home Assistant.

This integration has been tested on the Hikvision **DS-KIS703Y-P** kit:
the **DS-KV8103Y-IMPE2** door station and **DS-KH6320Y-WTPE2** indoor
station. It works with the linked Hik-Connect channel on that installation;
other Hikvision intercom kits may work too, but compatibility is not assumed.

## What it offers

- A setup wizard for Hik-Connect username and password.
- Device discovery followed by linked-channel selection.
- A normal Home Assistant camera entity.
- A continuous cloud video relay without port forwarding or local device admin
  access.
- A Home Assistant-hosted MJPEG stream for dashboards and browsers.
- An FFmpeg-generated MPEG-TS/H.264 stream for Frigate and other consumers.
- An optional RTSP/H.264 copy-mode publisher for Frigate and other consumers.
- Read-only Hik-Connect sensors for call state, connectivity, Wi-Fi, device
  clock, firmware, and available storage telemetry.
- Configurable cloud stream selector, output FPS, JPEG quality, and relay host.
- Snapshot, health, and statistics endpoints for troubleshooting.
- Automatic reconnect with bounded backoff when the cloud session ends.

This remains a read-only integration for device controls: microphone audio,
two-way talk, door unlocking, and other write operations are not exposed.

## Why it exists

Some Hikvision intercoms expose a linked camera channel through Hik-Connect,
but do not provide a usable local RTSP, ISAPI, or SDK stream. That means the
camera can work in the Hik-Connect app while producing no video in Home
Assistant.

This integration focuses on that gap: it signs in with the Hik-Connect account,
finds the linked channel, and keeps the cloud video relay running as a normal
Home Assistant camera and local stream.

## Installation

### HACS (Recommended)

1. Select the **Open in HACS** button at the top of this page.
2. If it is not listed yet, add this repository manually in HACS as a custom
   **Integration** repository.
3. Install **Hik-Connect Cloud Relay**.
4. Restart Home Assistant.
5. Go to **Settings → Devices & services → Add integration** and choose
   **Hik-Connect Cloud Relay**.

The repository must be publicly reachable by Home Assistant/HACS for the
button and custom-repository installation to work.

<details>
<summary>Manual installation</summary>

1. Copy the `custom_components/hikconnect_cloud_relay` directory into the
   `config/custom_components` directory of Home Assistant.
2. Restart Home Assistant.

</details>

### Upgrading from an earlier test build

Version 0.1.1 uses the unique Home Assistant domain `hikconnect_cloud_relay`
instead of the earlier `hikvision_intercom` domain. If you installed an
earlier test build, remove its `config/custom_components/hikvision_intercom`
directory and old config entry before installing this version; the domain
change is not migrated automatically.

During setup, enter the Hik-Connect account that can see the intercom. These
are the same account credentials used by the Hik-Connect app. A local device
administrator password is not required.

## Stream output

After setup, open the integration's options to choose:

| Option | Meaning |
| --- | --- |
| Cloud stream selector | `1` main candidate, `2` alternate candidate, `3` experimental candidate |
| MJPEG target FPS | `0` keeps the source cadence; a positive value limits output |
| JPEG quality | `2` is best/largest; `31` is smallest |
| Relay host | Hostname or IP used by external consumers to reach Home Assistant |
| Output mode | `legacy`, `rtsp`, or `both` during migration |

`legacy` preserves the current MJPEG and MPEG-TS outputs. `rtsp` publishes
H.264 without the legacy transcode, and `both` runs both paths while migrating
consumers. In RTSP-only mode, the camera entity returns its generated RTSP
source and the legacy HTTP media endpoints are intentionally unavailable.

The camera entity returns its stream source to Home Assistant. The relay also
provides these local endpoints:

```text
http://HOME_ASSISTANT:8123/api/hikconnect_cloud_relay/ENTRY_ID/stream.mjpeg
http://HOME_ASSISTANT:8123/api/hikconnect_cloud_relay/ENTRY_ID/stream.ts
http://HOME_ASSISTANT:8123/api/hikconnect_cloud_relay/ENTRY_ID/snapshot.jpg
http://HOME_ASSISTANT:8123/api/hikconnect_cloud_relay/ENTRY_ID/health
http://HOME_ASSISTANT:8123/api/hikconnect_cloud_relay/ENTRY_ID/stats
```

### Optional RTSP copy-mode output

The integration can publish the original H.264 access units through MediaMTX.
The cloud session, channel discovery, keepalives, reconnect logic, and the
default local MediaMTX server are managed by this integration. The RTSP
publisher remains independently supervised beside the legacy HTTP outputs.

Choose `RTSP` in the integration options. The integration derives a stable
path from the selected device serial and channel, for example:

```text
rtsp://127.0.0.1:8554/hikconnect/<Q-SERIAL>_1
```

No Home Assistant config-entry ID or RTSP URL needs to be entered. The
publisher uses FFmpeg with `-c:v copy`, TCP transport, and no audio. The
integration downloads a pinned MediaMTX binary into its persistent HA storage
and supervises it on port `8554` by default. The port must not be claimed by
another RTSP server or integration.

The publisher waits for SPS, PPS, and an IDR frame before sending a new
connection. It preserves the source GOP and cannot create new keyframes. A
publisher failure does not stop the Hik-Connect session or the legacy HTTP
outputs. After the cloud source reconnects, the publisher starts at a fresh
decodable keyframe.

RTSP-only mode uses Home Assistant's FFmpeg helper to create a JPEG on demand
for the still-image camera preview, including the iOS app. This snapshot is
only for the preview image; it does not re-encode the RTSP stream or affect
Frigate's copy-mode recording.

A minimal MediaMTX configuration is provided in
[`examples/mediamtx.yml`](examples/mediamtx.yml). The relay host and RTSP
server may be the same machine. If an existing external RTSP server is used
instead, it must remain available independently and the generated reader URL
shown on the camera entity should be used for Frigate readers.

## Frigate setup

<details>
<summary>Use the relay in Frigate</summary>

A Frigate container can consume the legacy MPEG-TS/H.264 endpoint with FFmpeg:

```yaml
cameras:
  front_door:
    ffmpeg:
      inputs:
        - path: http://homeassistant:8123/api/hikconnect_cloud_relay/ENTRY_ID/stream.ts
          input_args:
            - -f
            - mpegts
          roles:
            - detect
            - record
```

Use a hostname reachable from the consumer container and replace `ENTRY_ID`
with the Home Assistant config-entry ID. The MPEG-TS endpoint is FFmpeg-
transcoded H.264 and currently contains no audio track. H.264 parameter sets
are repeated at forced two-second keyframes so consumers that join an
already-running relay can begin decoding without waiting for the relay or Home
Assistant to restart.
The MJPEG endpoint remains available if a consumer needs it instead.

For the optional RTSP output, keep the camera definition stable and change
only the go2rtc source:

```yaml
go2rtc:
  streams:
    front_door:
       - rtsp://homeassistant:8554/hikconnect/<Q-SERIAL>_1

cameras:
  front_door:
    ffmpeg:
      inputs:
        - path: rtsp://127.0.0.1:8554/front_door
          input_args: preset-rtsp-restream
          roles:
            - detect
            - record
```

Frigate records the H.264 stream without re-encoding and decodes a separate
detection branch. Copy mode preserves the source quality and keyframe
cadence; it does not repair a damaged cloud stream or force exact segment
boundaries.

</details>

## Recording recovery and diagnostics

For cloud media expiry, `0.1.19` retries immediately after the RTP-idle watchdog
detects the failure. Login and startup failures still use bounded backoff.
In `0.1.20`, a sustained successful stream resets that failure backoff; publisher
resets also interrupt a pending output retry instead of waiting up to 30 seconds.
Established media is considered stalled after 10 seconds of RTP silence, checked
once per second. A cold start still allows 20 seconds for its first RTP packet;
never receiving media is a startup failure and retains backoff, rather than
being treated as normal session expiry.

For the managed local RTSP server, `rtsp_status: publishing` means decodable
input is queued but the RTSP path is not yet confirmed. `streaming` requires a
successful RTSP DESCRIBE. `rtsp_startup_seconds` measures first forwarded input
to the first successful readiness probe (approximately one-second resolution).
External publishers without a managed-path probe report successful forwarding
instead; this is not an end-to-end recording guarantee.

Measure the actual retained recordings, rather than treating process uptime or
RTP recovery time as continuous recording coverage:

```bash
python3 examples/recording_gap_report.py --camera front_door --hours 12 --minimum-gap 1
```

Run this on the Docker host (`--container` defaults to `frigate`). It reads the
container-local Frigate API, merges overlapping segments, and reports recording
coverage, gaps, and missing edges separately. Small gaps still reduce coverage
even when filtered from the displayed list. Retention rules can remove old
recordings; use a window inside continuous retention. Recent segments can still
be awaiting finalization, so the trailing edge is not automatically an outage.

Frigate's camera-level `ffmpeg.retry_interval` defaults to 10 seconds in 0.17.2.
After measuring a relay-only upgrade, a value of 2 seconds can reduce the next
consumer reconnect wait. This also increases attempts during a sustained outage.
Keep recording in copy mode; detection FPS does not reduce recording FPS.

## Current limitations

- RTSP-only mode owns a local MediaMTX server on port `8554` by default; use a
  separately supervised server only when deliberately configuring a non-local
  publisher target.
- This release is video-only. It does not expose a passive audio listener or
  implement Hik-Connect two-way audio/call control.
- The tested intercom delivered a continuous `640×480` cloud feed. The camera
  advertises higher-resolution profiles, but this relay does not claim 720p or
  1080p until the cloud path has been verified at that resolution.
- Video depends on the Hik-Connect cloud service and internet access.
- The media endpoint is intentionally unauthenticated so HA's stream consumer
  and services such as Frigate can read it. Keep the Home Assistant HTTP port
  on a trusted network and do not expose this endpoint directly to the
  internet.
- Hik-Connect is an unofficial, undocumented account/API surface and may
  change without notice.
- The relay host needs an FFmpeg executable. Home Assistant OS and the Home
  Assistant Container include FFmpeg; other installations need to provide it.

## Security and privacy

Home Assistant stores the Hik-Connect credentials in the integration's config
entry. The relay's health and statistics endpoints expose stream state and
counters only. Video is relayed through Hik-Connect's cloud service before it
reaches Home Assistant. Anyone who can reach the unauthenticated media URL can
view the selected stream, so network isolation or a suitable reverse proxy is
required for untrusted networks.

## Project status

This is an unofficial community integration. It is not affiliated with or
endorsed by Hikvision or Hik-Connect. Issues and hardware reports are welcome,
especially reports that include the device family, selected stream profile,
and redacted relay statistics.

## License

MIT. See [LICENSE](LICENSE).
