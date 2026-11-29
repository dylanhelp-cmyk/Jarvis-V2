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
| Cold wake over ten trials, including words spoken during greeting | Pending on target |
| Speaker-only echo and normal-volume interruptions | Pending on target |
| Room light, state restoration and satellite timer | Pending on target |
| Physical mute, button, dismissal and failure recovery | Pending on target |
| Voice change, persistence and OTA update | Pending on target |

Budget for cloud-assisted development and commissioning is US$5. Ordinary regression tests run offline.
