# Implementation and acceptance record

## Baseline

- Target hardware is the retail Voice Preview Edition with ESP32-S3, 8 MB PSRAM, 16 MB flash and onboard XMOS. USB chip and flash identity verified before writing.
- Voice PE 26.9.0 at `2644f4c794271d735d182ca7ebf899ed46164f4e`, ESPHome 2026.6.0, XMOS 1.3.1. Pin the wake model and bundled audio with the firmware source in the release.
- HAOS amd64 and Core 2026.11.3. The app uses the individual `/api/mcp/assist` endpoint with the satellite's registry identity and its Assist exposure settings.
- Local and cloud audio is mono PCM16 at 16 kHz. The app keeps the OpenAI key in private app storage. The PE holds its per-device credential and local CA. Wake detection runs on the PE. The app starts a new paid voice session at wake. Firmware and backend success are measured separately.

## Verification

The public app was installed from its repository on the target HAOS system. Its Ingress API returned the expected settings and enumerated native ESPHome devices. Simulator tests exercise overlapping input and playback, tool dispatch, disconnects, greeting verification and usage receipts. A private 16 MiB backup of the target was captured before installation. Keep secrets, private audio, home entity names and household network identifiers out of release evidence.

| Check | Result |
| --- | --- |
| USB target chip and flash | Verified ESP32-S3, 8 MB PSRAM, 16 MB flash |
| USB factory install and boot | Installed the 0.1.0 CI factory image after a full backup. Verified the written image and preserved NVS against the board. The running firmware replied to USB Improv with version 0.1.0. |
| Wi-Fi and Home Assistant identity | Improv confirmed Wi-Fi provisioning from the existing ESPHome secrets. The LAN MAC matched the existing room-assigned registry entry, and the PE's native API answered. The registration retained its Noise key while the newly installed firmware reported an unprovisioned native API. |
| Native encryption and local audio connection | Installed the key-free USB enrollment build of 0.1.0 with verified flash readback and NVS preservation. The wired capability reported ready for the intended hardware. The target acknowledged storing its existing native key. The app then paired through encrypted ESPHome and verified the device's TLS WebSocket hello. |
| HAOS app and OpenAI greeting | App 0.1.1 is running on the target HAOS installation. Its verified cache contains the Vesper clip for “Yes sir, how can I help?” The physical PE acknowledged loading the matching clip. |
| Candidate artifacts | The [0.1.1 prerelease](https://github.com/dylanhelp-cmyk/Jarvis-V2/releases/tag/v0.1.1) contains the factory and OTA images, manifest, and checksums. The preview manifest identifies the same release image and digests. |
| OTA from 0.1.0 to 0.1.1 | The PE failed to follow GitHub's signed release redirect. Its HTTP client reported `Out of buffer` before writing the image. The preview channel now serves the identical binary at an immutable, direct HTTPS URL. The PE reported 100% after roughly 15 seconds, booted the other application partition, reconnected via native encryption and authenticated the audio socket. Core and the device reported 0.1.1. Core registered the Assist satellite, firmware update and preview switch. [OTA manifest change](https://github.com/dylanhelp-cmyk/Jarvis-V2/commit/ec05ce338e569f836ec9a72e3ff6df81d90f417d) |
| Cold wake over ten trials, including words spoken during greeting | Pending on target |
| Speaker-only echo and normal-volume interruptions | Pending on target |
| Room light, state restoration and satellite timer | Pending on target |
| Physical mute, button, dismissal and failure recovery | Pending on target |
| Voice and greeting persistence | Changed the voice to Ripple and the greeting to “Right here, sir.” Verified the old Vesper clip remained during rendering, the PE acknowledged the replacement, and the same Ripple digest was present after an app restart and the OTA reboot. Restored Vesper and the original wording, then verified the new clip was on the PE. An in-room listening check is pending. |

Budget for cloud-assisted development and commissioning is US$5. Ordinary regression tests run offline.
