#pragma once

#include <deque>
#include <string>
#include <vector>

#include "esphome/core/automation.h"
#include "esphome/core/component.h"
#include "esphome/core/helpers.h"
#include "esphome/components/remote_base/remote_base.h"
#include "esphome/components/remote_receiver/remote_receiver.h"
#include "esphome/components/remote_transmitter/remote_transmitter.h"
#include "esphome/components/web_server_base/web_server_base.h"
#ifdef USE_MQTT
#include "esphome/components/mqtt/mqtt_client.h"
#endif

namespace esphome::ir_remote_ui {

static const size_t MAX_DEVICES = 24;
static const size_t MAX_BUTTONS = 160;
static const size_t MAX_PULSES = 500;
static const size_t MAX_NAME = 32;
// Firmware-Version; der IR-Hub liest sie aus der .bin-Datei (Markierung "IRBFW:<version>:<chip>;")
#define IRB_FW_VERSION "7"
#ifdef USE_ESP8266
#define IRB_CHIP "esp8266"
#else
#define IRB_CHIP "esp32c6"
#endif

// Wird ausgelöst, wenn der IR-Hub ein Update schickt (url, md5) – in der YAML an ota.http_request.flash gebunden
class OtaRequestTrigger final : public Trigger<std::string, std::string> {};

struct IrDevice {
  uint16_t id;
  std::string name;
};

struct IrButton {
  uint16_t id;
  uint16_t dev;
  std::string name;
  uint16_t len;  // Anzahl Pulse, 0 = noch nicht angelernt
};

class IrRemoteUi : public Component, public AsyncWebHandler, public remote_base::RemoteReceiverListener {
 public:
  void set_base(web_server_base::WebServerBase *base) { this->base_ = base; }
  void set_transmitter(remote_transmitter::RemoteTransmitterComponent *tx) { this->tx_ = tx; }
  void set_receiver(remote_receiver::RemoteReceiverComponent *rx) { this->rx_ = rx; }
  void set_carrier(uint32_t carrier) { this->carrier_ = carrier; }
  void set_ota_trigger(OtaRequestTrigger *t) { this->ota_trigger_ = t; }
  // Gespeicherten Gerätenamen übernehmen – läuft vor dem Start von WLAN, mDNS und MQTT
  void apply_saved_name();

  // Einrichtungsmodus: nur nach Druck auf die BOOT-Taste am Gerät, für 10 Minuten
  void start_setup(uint32_t seconds = 600);
  bool setup_active() const { return this->setup_on_ && (int32_t) (millis() - this->setup_until_) < 0; }

  void setup() override;
  void loop() override;
  void dump_config() override;
  // vor MQTT, damit Server-Adresse und Client-ID gesetzt sind, bevor verbunden wird
  float get_setup_priority() const override { return setup_priority::AFTER_WIFI + 1.0f; }

  // AsyncWebHandler
  bool canHandle(AsyncWebServerRequest *request) const override;
  void handleRequest(AsyncWebServerRequest *request) override;
  bool isRequestHandlerTrivial() const override { return true; }

  // RemoteReceiverListener
  bool on_receive(remote_base::RemoteReceiveData data) override;

 protected:
  std::string state_json_();
  std::string api_(const std::string &path, AsyncWebServerRequest *request, int &code);
  IrDevice *find_device_(uint16_t id);
  IrButton *find_button_(uint16_t id);
  static std::string clean_name_(const std::string &in);

  void load_();
  void save_meta_();
  void save_code_(uint16_t id, const std::vector<int16_t> &code);
  bool load_code_(uint16_t id, std::vector<int32_t> &out);
  void erase_code_(uint16_t id);
  std::string nvs_get_str_(const char *key);
  void nvs_set_str_(const char *key, const std::string &val);
#ifdef USE_MQTT
  void mqtt_setup_();
  void mqtt_send_(const std::string &payload);
  void publish_info_(const char *ota_state);
  uint32_t mqtt_learn_until_{0};
  bool was_connected_{false};
  void log_address_(const std::string &ip);
  std::string logged_ip_;
  uint32_t ip_check_at_{0};
  uint32_t ip_logged_at_{0};
  bool pending_ota_{false};
  std::string ota_url_, ota_md5_;
  bool pending_rename_{false};
  std::string rename_name_, rename_pw_;
  std::string topic_base_;
#endif
  std::string broker_;
  bool setup_on_{false};
  uint32_t setup_until_{0};
  bool pending_config_{false};
  std::string pending_broker_;
  std::string pending_password_;
  std::string pair_token_;   // Einmal-Code für die Kopplung per QR-Code, neu bei jedem BOOT-Druck
  std::string pair_string_();
  OtaRequestTrigger *ota_trigger_{nullptr};
  uint32_t reboot_at_{0};

  web_server_base::WebServerBase *base_{nullptr};
  remote_transmitter::RemoteTransmitterComponent *tx_{nullptr};
  remote_receiver::RemoteReceiverComponent *rx_{nullptr};
  uint32_t carrier_{38000};

  Mutex mutex_;
  std::vector<IrDevice> devices_;
  std::vector<IrButton> buttons_;
  uint16_t next_id_{1};

  // Arbeit für den Hauptloop (Webserver läuft in eigenem Task)
  std::deque<uint16_t> send_queue_;
  std::vector<uint16_t> erase_queue_;
  bool meta_dirty_{false};
  uint16_t pending_code_id_{0};
  std::vector<int16_t> pending_code_;

  // Anlernen
  uint16_t learn_id_{0};
  uint32_t learn_deadline_{0};
  uint16_t learned_id_{0};
  uint32_t last_rx_len_{0};
  uint32_t rx_count_{0};
  std::string message_{"Bereit"};
};

}  // namespace esphome::ir_remote_ui
