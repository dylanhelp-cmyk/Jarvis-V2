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

## Restore an earlier image

```powershell
python tools/commission.py restore --port COM4 --mac <PE-MAC> --image <private-backup-path>
```

For an independently created full-flash backup, append `--sha256 <digest-recorded-when-backed-up>`. The tool checks the stored identity when a companion JSON file is present, detects the attached chip, then verifies the flash contents after restoration. To reinstall the official stock firmware, use the [Voice PE recovery installer](https://esphome.github.io/home-assistant-voice-pe/).
