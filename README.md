# Jarvis V2

Jarvis connects a Home Assistant Voice Preview Edition to GPT-Live 1.1. Say **Hey Jarvis** and speak through the cached wake reply. The PE uses its onboard XMOS echo canceller, microphone array, and speaker. The Home Assistant app manages the OpenAI WebSocket and makes room-aware home control available through the native Assist tools.

## Install the app

1. In Home Assistant OS, open **Settings → Apps → App store → Repositories**. Add `https://github.com/dylanhelp-cmyk/Jarvis-V2`, select **Jarvis V2**, install, and start it. The initial target is amd64 HAOS and Core 2026.11.3.
2. Enable the built-in **Model Context Protocol** integration. Expose the entities you want to control to Assist and assign the Voice PE to its physical room.
3. Open the app's web UI and save an OpenAI project key with access to `gpt-live-1.1` and `gpt-6-luna`. The first save renders a short “Yes sir, how can I help?” clip in Vesper. Live sessions and rendering incur OpenAI usage.
4. Install the matching Jarvis factory image onto the PE over USB using Espressif's esptool. Use a data cable and verify the target MAC and ESP32-S3 identity before writing. Configure Wi-Fi with Improv and adopt the device in Home Assistant's ESPHome integration. Give it an area.
5. In the Jarvis app, refresh the device list, select the PE by its MAC, enter the LAN address of Home Assistant and select **Pair device**. The PE needs TCP access to port 8765. Wait for **Ready** and **On device** before the first conversation.

Use the hardware mute switch for privacy, the ring to adjust volume, and the center button to end a conversation. Inactivity closes a session after 30 seconds by default. The next wake starts fresh. Edit the greeting and select a voice in the app. The last verified clip remains available during rendering.

**Preferred speaker volume** sets the onboard speaker level to restore when the PE reconnects. **Current speaker volume** shows the level reported by the device. **Maximum voice boost** adjusts the greeting and Jarvis's replies independently of timer chimes and other media. Use **0 dB** for the original voice level. To try a native timer, say “Hey Jarvis, set a timer for ten seconds.” When the chime rings, press the center button to stop it.

## Hardware and recovery

Use the [USB commissioning guide](tools/USB.md) to verify the release, back up the PE, and install the factory image. Its helper can preserve Wi-Fi and native API credentials when the existing board's partition layout matches the release. Subsequent firmware updates use the OTA image through Home Assistant. The [official Voice PE USB installer](https://esphome.github.io/home-assistant-voice-pe/) restores the stock software.

## Development

Install `jarvis_v2/requirements.txt` and `pytest` in a Python 3.12 environment, then run `python -m pytest` in the repository root. These tests use simulated devices and services. The [device protocol](PROTOCOL.md) defines the firmware/app interface. The [implementation record](IMPLEMENTATION.md) tracks build pins and physical acceptance.
