# Voice PE USB commissioning

Use a USB data cable, close other serial monitors, and install `esptool==5.7.0` in the Python environment running these commands. Download all four matching release assets into the same directory. Substitute the actual port and the chip MAC reported by `inspect` below. The running firmware can use a different Wi-Fi MAC.

```powershell
python tools/commission.py verify --dist firmware/dist
python tools/commission.py inspect --port COM4
python tools/commission.py backup --port COM4 --mac <PE-MAC> --image <private-backup-path>
python tools/commission.py flash --port COM4 --mac <PE-MAC> --dist firmware/dist --preserve-nvs
```

The backup contains the device's saved credentials. Choose a private directory outside the repository. The helper saves the complete 16 MiB flash and a companion JSON file with the MAC and digest. Keep both.

To preview NVS compatibility without connecting a board, run `python tools/commission.py verify --dist firmware/dist --compare-backup <private-backup-path>`. This reads only the partition table from the backup. The flash command repeats the check against the attached board.

`--preserve-nvs` requires identical partition tables, checks the partition checksum and leaves every NVS and NVS-key sector untouched. It verifies each preserved partition on the chip after the write. Wi-Fi and ESPHome pairing can carry over if the firmware versions use compatible settings. For a normal install with Wi-Fi onboarding, omit this flag. A normal factory flash writes the full merged image at offset zero.

## Connect to Wi-Fi

To reuse existing `wifi_ssid` and `wifi_password` entries, install `PyYAML` and `pyserial` on the local computer. Use the confirmed USB serial number, expected ESPHome device name (without `.local`), and paths to the ESPHome and Home Assistant secrets files. The two paths may point to the same file. You can use an already authenticated network share. The helper checks USB and runtime identity before reading the Wi-Fi settings and sends them directly over USB.

```powershell
python -m serial.tools.list_ports -v
python tools/provision_wifi.py --port COM4 --usb-serial "<USB-serial>" --device-name "<ESPHome-device-name>" --secrets "<ESPHome-secrets-path>" --parent-secrets "<HA-secrets-path>"
```

If the PE needs Wi-Fi, use **Settings → Devices & services → Discovered → Improv via BLE** in Home Assistant with a nearby Bluetooth adapter or active proxy. Approve provisioning with the PE's center button when prompted and enter the Wi-Fi credentials in Home Assistant. The Companion app can also onboard the PE. On Windows, connect the PE over USB, open ESPHome Web in Edge or Chrome, select **Connect**, and use the Wi-Fi configuration action when offered. After the PE joins Wi-Fi, add the discovered ESPHome device in Home Assistant. [Official Voice PE onboarding](https://support.nabucasa.com/hc/en-us/articles/25918770371229-Getting-started-with-Home-Assistant-Voice-Preview-Edition) · [ESPHome Web](https://web.esphome.io/)

## Restore the existing ESPHome pairing over USB

If Home Assistant has a key for this PE but the PE reports a blank native encryption key after a firmware installation, the pinned ESPHome 2026.6.0 firmware only offers plaintext first-time key provisioning on the LAN. Use the temporary wired enrollment build to restore the existing pairing over the physical USB cable. The build contains no device credentials. Its USB command accepts one key and its native network API starts accepting connections after that key is active.

On Windows, run the build from an ESPHome 2026.6.0 Python environment. It exports the pinned Jarvis 0.1.0 source and writes its compiler log, images and checksums under the current user's local application data directory. The final line gives the image directory. The repository's normal release build rejects enrollment images.

```powershell
python tools/build_usb_enrollment.py
python tools/commission.py verify --dist <private-image-directory> --compare-backup <private-backup-path>
python tools/commission.py flash --port COM4 --mac <USB-chip-MAC> --dist <private-image-directory> --preserve-nvs
python tools/enroll_usb.py --check --port COM4 --usb-serial <USB-serial> --device-name <ESPHome-device-name> --network-mac <registered-network-MAC>
python tools/enroll_usb.py --port COM4 --usb-serial <USB-serial> --device-name <ESPHome-device-name> --network-mac <registered-network-MAC> --device-yaml <device-YAML-path> --parent-secrets <HA-secrets-path>
```

The enrollment command checks the device's USB serial, runtime name, full network MAC and firmware capability before reading the selected device YAML's `api.encryption.key` reference. The YAML filename must match the device name. The helper resolves that reference from the ESPHome secrets file or its explicitly selected parent, then sends it directly over USB. A `locked` status means the device already has a key. Verify the original ESPHome integration reconnects, then install the public OTA image through the PE's firmware update entity. The public image reads the same ESPHome key preference.

## Restore an earlier image

```powershell
python tools/commission.py restore --port COM4 --mac <PE-MAC> --image <private-backup-path>
```

For an independently created full-flash backup, append `--sha256 <digest-recorded-when-backed-up>`. The tool checks the stored identity when a companion JSON file is present, detects the attached chip, then verifies the flash contents after restoration. To reinstall the official stock firmware, use the [Voice PE recovery installer](https://esphome.github.io/home-assistant-voice-pe/).
