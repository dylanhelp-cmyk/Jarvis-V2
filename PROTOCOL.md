# Jarvis V2 wire contract v1

The PE maintains a certificate-verified TLS WebSocket to the app at `/device`, with an individual `Authorization: Bearer <token>` header. Provision its URL, CA PEM and token using the encrypted ESPHome action `jarvis_pair(endpoint, ca_pem, token)`. Tokens are issued against a single HA registry device, whose ESP MAC must match the hello. Ingress is a separate listener.

UTF-8 JSON controls use a `type` field. The PE sends `hello` with `version:1`, `mac`, and `cache_sha256` (empty if absent). App sends `config` with numeric `mic_gain` (linear multiplier) and `volume` (0..1). On settings change, apply gain/volume at a safe audio boundary. Idle sockets carry no microphone audio.

On local wake the PE picks a nonzero uint32 `sid`, sends `wake` with `sid`, starts local cached playback and streams microphone PCM immediately. All live PCM and controls are scoped to this sid. App sends `ready` upon cloud start. PE sends `activity` with `sid`, `speaking` and `playing` booleans (actual non-silent user/speaker activity, including greeting), and optional `greeting_ms` from wake to first rendered sample. Update on transitions and at least every 250 ms in session. PE sends `end` with `sid` and `reason` for physical exits. App sends `end` with `sid`, `reason` (including `idle`, `dismissed`, `unavailable`, `overrun`); an error or link loss while active plays the local unavailable cue. Ignore stale session IDs. End flushes local queues and releases session data. A session never resumes across a broken connection.

Each binary message has one byte kind, then four bytes big-endian sid, then payload. Kind 1 = PE to app mic, 2 = app to PE playback, 3 = app to PE greeting-cache data (sid 0). PCM is raw mono little-endian signed 16-bit 16 kHz, typically 20 ms/640 bytes per live packet. Preserve every sample including silence. On overflow abort visibly rather than silently dropping words.

Only while idle, app sends `cache_begin` with `sha256` and `size` (bytes, max 256000), kind-3 binary chunks, then `cache_end` with `sha256`. PE verifies size and SHA-256, atomically swaps the inactive buffer, sends `cache_ack` with `sha256`. A partial transfer never invalidates the old clip. If woken during transfer, use the prior verified clip. Reconcile cache on reconnect. PE may send `error` with `reason` and optional `sid` for diagnostics.

## Acceptance

Measure wake-to-first-render time over ten wakes (target <=250 ms), opening words during the local reply, and at least nine understood interruptions out of ten at normal volume. Check speaker-only playback at low/normal/high volume causes zero unintended actions or self-conversations. Test mute, dismissal, 30 s idle, disconnect, fresh wake, exact-once tool dispatch per call ID, the selected room light with state restoration, and a native PE timer. Verify settings persistence, app install and OTA. Record measured results and outstanding trials in IMPLEMENTATION.md.
