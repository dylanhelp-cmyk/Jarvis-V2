"""Voice PE duplex audio and pairing component."""
import wave
from pathlib import Path

import esphome.automation as automation
import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import esp32, media_player, microphone, socket, speaker
from esphome.const import CONF_ID, CONF_TRIGGER_ID
from esphome.core import HexInt

DEPENDENCIES = ["api", "esp32", "wifi", "microphone", "speaker", "media_player"]
AUTO_LOAD = ["json", "sha256"]
ns = cg.esphome_ns.namespace("jarvis_voice")
JarvisVoice = ns.class_("JarvisVoice", cg.Component)
PhaseTrigger = ns.class_("PhaseTrigger", automation.Trigger.template(cg.int_))
CONFIG_SCHEMA = cv.Schema({
    cv.GenerateID(): cv.declare_id(JarvisVoice),
    cv.Required("microphone"): cv.use_id(microphone.Microphone),
    cv.Required("speaker"): cv.use_id(speaker.Speaker),
    cv.Required("media_player"): cv.use_id(media_player.MediaPlayer),
    cv.GenerateID("boot_greeting"): cv.declare_id(cg.uint8),
    cv.GenerateID("boot_error"): cv.declare_id(cg.uint8),
    cv.Optional("on_phase"): automation.validate_automation({
        cv.GenerateID(CONF_TRIGGER_ID): cv.declare_id(PhaseTrigger),
    }),
}).extend(cv.COMPONENT_SCHEMA)
CONFIG_SCHEMA = cv.All(CONFIG_SCHEMA, socket.consume_sockets(1, "jarvis_voice"))


async def to_code(config):
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    mic = await cg.get_variable(config["microphone"])
    sink = await cg.get_variable(config["speaker"])
    player = await cg.get_variable(config["media_player"])
    cg.add(var.set_devices(mic, sink, player))
    for key, filename, setter in [
        ("boot_greeting", "greeting", var.set_greeting),
        ("boot_error", "unavailable", var.set_error),
    ]:
        with wave.open(str(Path(__file__).parent / "assets" / (filename + ".wav")), "rb") as clip:
            data = clip.readframes(clip.getnframes())
        array = cg.progmem_array(config[key], [HexInt(v) for v in data])
        cg.add(setter(array, len(data)))
    for conf in config.get("on_phase", []):
        trigger = cg.new_Pvariable(conf[CONF_TRIGGER_ID], var)
        await automation.build_automation(trigger, [(cg.int_, "phase")], conf)
    esp32.add_idf_component(name="espressif/esp_websocket_client", ref="1.8.0")
