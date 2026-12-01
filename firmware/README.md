# Voice PE firmware

This firmware targets the retail Home Assistant Voice Preview Edition with 16 MB flash and 8 MB PSRAM. It retains the upstream ESPHome device identity, microphone mute, dial, LED ring, native timers, media mixer, and USB/BLE Wi-Fi provisioning. The Jarvis component uses the built-in speaker. Leave the headphone jack empty.

## Build and update

Use Python 3.12 with `esphome==2026.6.0`, or the `ghcr.io/esphome/esphome:2026.6.0` container. From the repository root run these commands.

```console
python -m unittest discover -s firmware/tests
python firmware/build.py
```

The build verifies the ESP-IDF component lock and writes factory and OTA binaries, their release manifest, and `SHA256SUMS` under `firmware/dist`. Install `jarvis-voice-pe.factory.bin` by USB at offset zero. Use the device's Home Assistant firmware update entity for subsequent releases. The entity checks the latest stable Jarvis release manifest, which identifies a version-specific OTA image. A USB install can require Wi-Fi and API pairing again. The official USB installer restores the stock image. [Voice PE recovery](https://esphome.github.io/home-assistant-voice-pe/)

Add the board to Home Assistant through its ESPHome integration before pairing it from the Jarvis app. The device restarts once after first establishing the Home Assistant encryption key. Pairing supplies the device's own WSS URL, certificate authority and bearer token. Credentials are saved together in ESP32 NVS. A factory reset erases them.

For hardware acceptance, turn on the device's **Preview firmware** switch. From firmware 0.1.2, both preview and stable manifests use direct GitHub raw URLs. Each tagged release publishes the OTA binary under `releases/vX.Y.Z/` on the `firmware-assets` branch. The workflow pins the manifest to the artifact commit and compares the direct HTTP response with the compiled binary before publishing the GitHub prerelease and advancing preview. USB and OTA images, the pinned manifest and checksums are also available on the release page.

After the tests on the physical PE pass and their results are recorded, a maintainer can run `gh workflow run promote-firmware.yml --ref main -f tag=vX.Y.Z` with the accepted release tag. The workflow rechecks the published assets and the direct OTA download, advances the stable manifest, and marks the GitHub release as stable. Devices on the stable channel see their first update after that first promotion.

## Audio path

The XMOS delivers two 32-bit channels at 16 kHz. Jarvis selects the AEC tap on channel 0 and applies microphone gain before conversion to PCM16. The wake detector uses channel 1 with the upstream noise-suppression tap. The app sends mono PCM16 at 16 kHz. A dedicated source resamples it to the stock 48 kHz mixer, DAC and internal speaker. Dial changes still use the stock media player. [XMOS source](https://github.com/esphome/voice-kit-xmos-firmware/blob/v1.3.1/src/ffva/src/main.c)

At wake the firmware starts forwarding microphone samples and plays its verified greeting. To preserve words joined to “Hey Jarvis,” it retains the most recent 240 ms in volatile device memory while listening locally. A confirmed wake sends that prefix followed by live capture. Physical and software mute erase the buffer and suspend collection until unmute. The app stores the persistent greeting. The device caches it in PSRAM and exchanges its SHA-256 on reconnect. Updates use a separate buffer and a checked swap. The firmware carries a short spoken fallback and a connection-error cue. The input energy estimate and DAC callbacks provide activity diagnostics while the audio stream continues. [App and device protocol](../PROTOCOL.md)

## Upstream sources

- The hardware YAML, sounds and `voice_kit` component derive from release 26.9.0, commit `2644f4c794271d735d182ca7ebf899ed46164f4e`. Source notices are in `LICENSE.upstream` and `sounds/LICENSE.md`. The ESPHome toolchain selects ESP-IDF 5.5.4. The Voice Kit component verifies the upstream XMOS 1.3.1 upgrade image during configuration. [Upstream firmware](https://github.com/esphome/home-assistant-voice-pe/tree/2644f4c794271d735d182ca7ebf899ed46164f4e)
- The Hey Jarvis and VAD assets come from the ESPHome model collection. Their manifests, model weights, LICENSE and NOTICE are bundled. The upstream timer Stop model comes from Kevin Ahrendt's release and retains its manifest and license. [Wake models](https://github.com/esphome/micro-wake-word-models/tree/40ff33f57f8fc6ad71a75ef085abbf742495b225/models/v2) · [Stop model](https://github.com/kahrendt/microWakeWord/releases/tag/stop)
- The two fallback WAV clips are locally synthesized English speech. The app generates the user-selected greeting separately.
