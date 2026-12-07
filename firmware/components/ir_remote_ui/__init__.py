from esphome import automation
import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import remote_base, remote_receiver, remote_transmitter, web_server_base
from esphome.components.web_server_base import CONF_WEB_SERVER_BASE_ID
from esphome.const import CONF_ID, CONF_TRIGGER_ID
from esphome.core import CORE

AUTO_LOAD = ["web_server_base"]
DEPENDENCIES = ["network", "remote_transmitter", "remote_receiver"]

CONF_TRANSMITTER_ID = "transmitter_id"
CONF_RECEIVER_ID = "receiver_id"
CONF_CARRIER = "carrier_frequency"
CONF_ON_OTA_REQUEST = "on_ota_request"

ir_remote_ui_ns = cg.esphome_ns.namespace("ir_remote_ui")
IrRemoteUi = ir_remote_ui_ns.class_("IrRemoteUi", cg.Component)
OtaRequestTrigger = ir_remote_ui_ns.class_(
    "OtaRequestTrigger", automation.Trigger.template(cg.std_string, cg.std_string)
)

CONFIG_SCHEMA = cv.Schema(
    {
        cv.GenerateID(): cv.declare_id(IrRemoteUi),
        cv.GenerateID(CONF_WEB_SERVER_BASE_ID): cv.use_id(web_server_base.WebServerBase),
        cv.Required(CONF_TRANSMITTER_ID): cv.use_id(remote_transmitter.RemoteTransmitterComponent),
        cv.Required(CONF_RECEIVER_ID): cv.use_id(remote_receiver.RemoteReceiverComponent),
        cv.Optional(CONF_CARRIER, default="38kHz"): cv.frequency,
        cv.Optional(CONF_ON_OTA_REQUEST): automation.validate_automation(
            {cv.GenerateID(CONF_TRIGGER_ID): cv.declare_id(OtaRequestTrigger)}, single=True
        ),
    }
).extend(cv.COMPONENT_SCHEMA)


async def to_code(config):
    if CORE.is_esp8266:
        # Einstellungen und angelernte Tasten liegen auf dem ESP8266 im LittleFS
        cg.add_library("LittleFS", None)
    var = cg.new_Pvariable(config[CONF_ID])
    # Umbenannter Blaster: Namen sofort setzen, bevor WLAN/mDNS/MQTT starten
    cg.add(var.apply_saved_name())
    await cg.register_component(var, config)
    base = await cg.get_variable(config[CONF_WEB_SERVER_BASE_ID])
    cg.add(var.set_base(base))
    cg.add(var.set_transmitter(await cg.get_variable(config[CONF_TRANSMITTER_ID])))
    receiver = await cg.get_variable(config[CONF_RECEIVER_ID])
    cg.add(var.set_receiver(receiver))
    # Listener-Platz muss beim Codegen reserviert werden, sonst bekommt die Komponente keine Signale
    remote_base.add_listener(receiver, var)
    cg.add(var.set_carrier(int(config[CONF_CARRIER])))
    if CONF_ON_OTA_REQUEST in config:
        conf = config[CONF_ON_OTA_REQUEST]
        trig = cg.new_Pvariable(conf[CONF_TRIGGER_ID])
        cg.add(var.set_ota_trigger(trig))
        await automation.build_automation(trig, [(cg.std_string, "url"), (cg.std_string, "md5")], conf)
