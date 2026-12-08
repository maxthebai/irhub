#include "ir_remote_ui.h"
#include "web_page.h"

#include <algorithm>
#include <cstdlib>

#include "esphome/core/application.h"
#include "esphome/core/hal.h"
#include "esphome/core/log.h"
#include "esphome/components/network/util.h"

#include "esphome/core/helpers.h"
#ifdef USE_ESP32
#include <nvs.h>
#include <nvs_flash.h>
#endif
#ifdef USE_ESP8266
#include <LittleFS.h>
#endif
#ifdef USE_WIFI
#include "esphome/components/wifi/wifi_component.h"
#endif

namespace esphome::ir_remote_ui {

static const char *const TAG = "ir_remote_ui";
static const char *const NVS_NS = "irui";
static const uint32_t LEARN_TIMEOUT_MS = 20000;
// Markierung, an der der IR-Hub hochgeladene Firmware erkennt (Version und Chip)
extern "C" const char IRB_FW_MARK[] __attribute__((used)) = "IRBFW:" IRB_FW_VERSION ":" IRB_CHIP ";";

// Application speichert den Namen privat. Diese (standardkonforme) Konstruktion gibt Zugriff darauf,
// damit ein im IR-Hub umbenannter Blaster mit dem neuen Namen startet (WLAN-Hostname, mDNS, MQTT).
namespace {
template<typename Tag, typename Tag::type M> struct Rob {
  friend typename Tag::type get(Tag) { return M; }
};
struct AppNameTag {
  using type = StringRef Application::*;
  friend type get(AppNameTag);
};
struct AppFriendlyTag {
  using type = StringRef Application::*;
  friend type get(AppFriendlyTag);
};
template struct Rob<AppNameTag, &Application::name_>;
template struct Rob<AppFriendlyTag, &Application::friendly_name_>;
char g_name_buf[33];
}  // namespace

// Gültiger Gerätename = gültiger Hostname: a-z, 0-9, Bindestrich, 3–31 Zeichen
static bool valid_devname(const std::string &n) {
  if (n.size() < 3 || n.size() > 31 || n[0] == '-' || n.back() == '-')
    return false;
  for (char c : n)
    if (!((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '-'))
      return false;
  return n.rfind("irhub", 0) != 0;
}

static bool valid_md5(const std::string &m) {
  if (m.size() != 32)
    return false;
  for (char c : m)
    if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f')))
      return false;
  return true;
}

static std::string local_ip() {
  for (auto &ip : network::get_ip_addresses()) {
    if (ip.is_ip4()) {
      char buf[48];
      ip.str_to(buf);
      return buf;
    }
  }
  return "";
}

// ---------------------------------------------------------------- Hilfen
static std::string json_escape(const std::string &s) {
  std::string out;
  out.reserve(s.size() + 2);
  for (char c : s) {
    switch (c) {
      case '"': out += "\\\""; break;
      case '\\': out += "\\\\"; break;
      case '\n': out += "\\n"; break;
      case '\r': break;
      case '\t': out += ' '; break;
      default:
        if (static_cast<unsigned char>(c) < 0x20) break;
        out += c;
    }
  }
  return out;
}

static uint16_t parse_id(const std::string &s) {
  long v = strtol(s.c_str(), nullptr, 10);
  return (v > 0 && v < 65535) ? static_cast<uint16_t>(v) : 0;
}

std::string IrRemoteUi::clean_name_(const std::string &in) {
  std::string s;
  for (char c : in) {
    if (static_cast<unsigned char>(c) >= 0x20)
      s += c;
  }
  // Leerzeichen am Rand entfernen
  size_t a = s.find_first_not_of(' ');
  if (a == std::string::npos)
    return "";
  size_t b = s.find_last_not_of(' ');
  s = s.substr(a, b - a + 1);
  if (s.size() > MAX_NAME) {
    s.resize(MAX_NAME);
    // keine halben UTF-8-Zeichen stehen lassen
    while (!s.empty() && (static_cast<unsigned char>(s.back()) & 0xC0) == 0x80)
      s.pop_back();
    if (!s.empty() && (static_cast<unsigned char>(s.back()) & 0xC0) == 0xC0)
      s.pop_back();
  }
  return s;
}

IrDevice *IrRemoteUi::find_device_(uint16_t id) {
  for (auto &d : this->devices_)
    if (d.id == id)
      return &d;
  return nullptr;
}

IrButton *IrRemoteUi::find_button_(uint16_t id) {
  for (auto &b : this->buttons_)
    if (b.id == id)
      return &b;
  return nullptr;
}

// ---------------------------------------------------------------- Speicher
// ESP32: NVS (wie bisher, vorhandene Daten bleiben lesbar). ESP8266: kleine Dateien im LittleFS.
#ifdef USE_ESP32
static bool kv_read(const char *key, std::vector<uint8_t> &out) {
  nvs_handle_t h;
  if (nvs_open(NVS_NS, NVS_READONLY, &h) != ESP_OK)
    return false;
  size_t len = 0;
  bool ok = false;
  if (nvs_get_blob(h, key, nullptr, &len) == ESP_OK && len > 0) {
    out.resize(len);
    ok = nvs_get_blob(h, key, out.data(), &len) == ESP_OK;
  }
  nvs_close(h);
  return ok;
}
static bool kv_write(const char *key, const void *data, size_t len) {
  nvs_handle_t h;
  if (nvs_open(NVS_NS, NVS_READWRITE, &h) != ESP_OK)
    return false;
  esp_err_t e = nvs_set_blob(h, key, data, len);
  if (e == ESP_OK)
    e = nvs_commit(h);
  nvs_close(h);
  return e == ESP_OK;
}
static void kv_erase(const char *key) {
  nvs_handle_t h;
  if (nvs_open(NVS_NS, NVS_READWRITE, &h) != ESP_OK)
    return;
  nvs_erase_key(h, key);
  nvs_commit(h);
  nvs_close(h);
}
static std::string kv_get_str(const char *key) {
  nvs_handle_t h;
  if (nvs_open(NVS_NS, NVS_READONLY, &h) != ESP_OK)
    return "";
  size_t len = 0;
  std::string out;
  if (nvs_get_str(h, key, nullptr, &len) == ESP_OK && len > 1) {
    out.resize(len);
    if (nvs_get_str(h, key, &out[0], &len) == ESP_OK)
      out.resize(len - 1);
    else
      out.clear();
  }
  nvs_close(h);
  return out;
}
static void kv_set_str(const char *key, const std::string &val) {
  nvs_handle_t h;
  if (nvs_open(NVS_NS, NVS_READWRITE, &h) != ESP_OK)
    return;
  if (val.empty())
    nvs_erase_key(h, key);
  else
    nvs_set_str(h, key, val.c_str());
  nvs_commit(h);
  nvs_close(h);
}
#else
static bool g_fs_ok = false;
static bool fs_begin() {
  if (!g_fs_ok) {
    g_fs_ok = LittleFS.begin();
    if (!g_fs_ok) {
      ESP_LOGW(TAG, "LittleFS wird formatiert");
      g_fs_ok = LittleFS.format() && LittleFS.begin();
    }
  }
  return g_fs_ok;
}
static String kv_path(const char *key) { return String("/irui/") + key; }
static bool kv_read(const char *key, std::vector<uint8_t> &out) {
  if (!fs_begin())
    return false;
  File f = LittleFS.open(kv_path(key), "r");
  if (!f)
    return false;
  out.resize(f.size());
  size_t n = out.empty() ? 0 : f.read(out.data(), out.size());
  f.close();
  return n == out.size() && !out.empty();
}
static bool kv_write(const char *key, const void *data, size_t len) {
  if (!fs_begin())
    return false;
  // erst in eine Hilfsdatei schreiben, dann umbenennen – ein Stromausfall zerstört so nie den alten Stand
  String tmp = kv_path(key) + ".tmp";
  File f = LittleFS.open(tmp, "w");
  if (!f)
    return false;
  size_t n = f.write(static_cast<const uint8_t *>(data), len);
  f.close();
  if (n != len)
    return false;
  LittleFS.remove(kv_path(key));
  return LittleFS.rename(tmp, kv_path(key));
}
static void kv_erase(const char *key) {
  if (fs_begin())
    LittleFS.remove(kv_path(key));
}
static std::string kv_get_str(const char *key) {
  std::vector<uint8_t> v;
  if (!kv_read(key, v))
    return "";
  return std::string(v.begin(), v.end());
}
static void kv_set_str(const char *key, const std::string &val) {
  if (val.empty())
    kv_erase(key);
  else
    kv_write(key, val.data(), val.size());
}
#endif

// ---------------------------------------------------------------- Lebenszyklus
void IrRemoteUi::apply_saved_name() {
  std::string n = this->nvs_get_str_("devname");
  if (n.empty() || !valid_devname(n))
    return;
  memcpy(g_name_buf, n.c_str(), n.size() + 1);
  App.*get(AppNameTag()) = StringRef(g_name_buf, n.size());
  App.*get(AppFriendlyTag()) = StringRef(g_name_buf, n.size());
#ifdef USE_MQTT
  // MQTT hat Topics schon mit dem alten Namen vorbereitet
  auto *m = mqtt::global_mqtt_client;
  if (m != nullptr) {
    m->set_topic_prefix(n);
    m->set_birth_message(mqtt::MQTTMessage{.topic = n + "/status", .payload = "online", .qos = 0, .retain = true});
    m->set_last_will(mqtt::MQTTMessage{.topic = n + "/status", .payload = "offline", .qos = 0, .retain = true});
    m->set_shutdown_message(mqtt::MQTTMessage{.topic = n + "/status", .payload = "offline", .qos = 0, .retain = true});
  }
#endif
}

void IrRemoteUi::setup() {
  ESP_LOGI(TAG, "%s %s", IRB_FW_MARK, App.get_name().c_str());
  this->load_();
  this->broker_ = this->nvs_get_str_("broker");
#ifdef USE_MQTT
  this->mqtt_setup_();
#endif
  if (this->base_ == nullptr) {
    this->mark_failed();
    return;
  }
  this->base_->init();
  this->base_->add_handler(this);
}

void IrRemoteUi::dump_config() {
  ESP_LOGCONFIG(TAG, "IR-Blaster %s, Firmware %s: %u Geräte, %u Tasten, Träger %u Hz", App.get_name().c_str(), IRB_FW_MARK,
                (unsigned) this->devices_.size(), (unsigned) this->buttons_.size(), (unsigned) this->carrier_);
}

void IrRemoteUi::log_address_(const std::string &ip) {
  const char *n = App.get_name().c_str();
  ESP_LOGI(TAG, "WLAN verbunden – IP-Adresse: %s  ·  Name: %s  ·  Seite: http://%s/ oder http://%s.local/", ip.c_str(),
           n, ip.c_str(), n);
}

void IrRemoteUi::loop() {
  if (this->reboot_at_ != 0 && (int32_t) (millis() - this->reboot_at_) > 0) {
    this->reboot_at_ = 0;
    App.safe_reboot();
  }
  // IP-Adresse ins Log: beim Verbinden/bei Änderung und danach alle 5 Minuten (für später geöffnete Logs)
  uint32_t now_ms = millis();
  if (now_ms - this->ip_check_at_ >= 1000) {
    this->ip_check_at_ = now_ms;
    std::string ip = local_ip();
    if (ip != this->logged_ip_) {
      this->logged_ip_ = ip;
      this->ip_logged_at_ = now_ms;
      if (ip.empty())
        ESP_LOGW(TAG, "WLAN getrennt – keine IP-Adresse");
      else
        this->log_address_(ip);
    } else if (!ip.empty() && now_ms - this->ip_logged_at_ >= 300000) {
      this->ip_logged_at_ = now_ms;
      this->log_address_(ip);
    }
  }
  uint16_t send_id = 0;
  uint16_t code_id = 0;
  std::vector<int16_t> code;
  std::vector<uint16_t> erase;
  bool meta = false;
  {
    LockGuard lock(this->mutex_);
    if (this->learn_id_ != 0 && (int32_t) (millis() - this->learn_deadline_) > 0) {
      this->learn_id_ = 0;
      this->message_ = "Anlernen abgebrochen: kein Signal empfangen";
    }
    if (!this->send_queue_.empty()) {
      send_id = this->send_queue_.front();
      this->send_queue_.pop_front();
    }
    if (this->pending_code_id_ != 0) {
      code_id = this->pending_code_id_;
      code.swap(this->pending_code_);
      this->pending_code_id_ = 0;
    }
    erase.swap(this->erase_queue_);
    meta = this->meta_dirty_;
    this->meta_dirty_ = false;
  }

  if (this->pending_config_) {
    std::string b, pw;
    {
      LockGuard lock(this->mutex_);
      b = this->pending_broker_;
      pw = this->pending_password_;
      this->pending_config_ = false;
    }
    this->nvs_set_str_("broker", b);
    if (!pw.empty())
      this->nvs_set_str_("mqttpw", pw);
    this->setup_on_ = false;
    this->reboot_at_ = millis() + 1500;
  }
  if (code_id != 0)
    this->save_code_(code_id, code);
  for (uint16_t id : erase)
    this->erase_code_(id);
  if (meta)
    this->save_meta_();

#ifdef USE_MQTT
  bool conn = mqtt::global_mqtt_client->is_connected();
  if (conn && !this->was_connected_)
    this->publish_info_("");
  this->was_connected_ = conn;
  if (this->pending_rename_) {
    this->pending_rename_ = false;
    ESP_LOGW(TAG, "Umbenennen in %s, Neustart", this->rename_name_.c_str());
    this->nvs_set_str_("devname", this->rename_name_);
    this->nvs_set_str_("mqttpw", this->rename_pw_);
    this->reboot_at_ = millis() + 800;
  }
  if (this->pending_ota_) {
    this->pending_ota_ = false;
    if (this->ota_trigger_ != nullptr) {
      ESP_LOGW(TAG, "Firmware-Update vom Server: %s", this->ota_url_.c_str());
      this->publish_info_("läuft");
      this->ota_trigger_->trigger(this->ota_url_, this->ota_md5_);
      // Bei Erfolg startet der Blaster neu – wer hier ankommt, hatte einen Fehler
      this->publish_info_("Fehler");
    }
  }
#endif

  if (send_id != 0) {
    std::vector<int32_t> raw;
    std::string label;
    bool ok = this->load_code_(send_id, raw);
    {
      LockGuard lock(this->mutex_);
      IrButton *b = this->find_button_(send_id);
      label = b ? b->name : std::string("Taste");
    }
    if (ok && !raw.empty()) {
      auto call = this->tx_->transmit();
      call.get_data()->set_carrier_frequency(this->carrier_);
      call.get_data()->set_data(raw);
      call.perform();
      LockGuard lock(this->mutex_);
      this->message_ = "„" + label + "“ gesendet";
    } else {
      LockGuard lock(this->mutex_);
      this->message_ = "„" + label + "“ ist noch nicht angelernt";
    }
  }
}

bool IrRemoteUi::on_receive(remote_base::RemoteReceiveData data) {
  const auto &raw = data.get_raw_data();
  if (raw.size() < 8)
    return false;  // Störimpuls
#ifdef USE_MQTT
  if (this->mqtt_learn_until_ != 0 && (int32_t) (millis() - this->mqtt_learn_until_) < 0) {
    this->mqtt_learn_until_ = 0;
    std::string p = std::to_string(this->carrier_) + ";";
    size_t n = std::min(raw.size(), MAX_PULSES);
    for (size_t i = 0; i < n; i++) {
      if (i)
        p += ',';
      p += std::to_string((int) raw[i]);
    }
    mqtt::global_mqtt_client->publish(this->topic_base_ + "/learned", p, 1);
    LockGuard lock(this->mutex_);
    this->message_ = "Code an den Server geschickt (" + std::to_string(n) + " Pulse)";
    return false;
  }
#endif
  LockGuard lock(this->mutex_);
  this->last_rx_len_ = raw.size();
  this->rx_count_++;
  if (this->learn_id_ == 0) {
    this->message_ = "Signal empfangen (" + std::to_string(raw.size()) + " Pulse)";
    return false;
  }
  IrButton *b = this->find_button_(this->learn_id_);
  if (b == nullptr) {
    this->learn_id_ = 0;
    return false;
  }
  size_t n = std::min(raw.size(), MAX_PULSES);
  this->pending_code_.resize(n);
  for (size_t i = 0; i < n; i++) {
    int32_t v = raw[i];
    this->pending_code_[i] = static_cast<int16_t>(std::max<int32_t>(-32767, std::min<int32_t>(32767, v)));
  }
  this->pending_code_id_ = b->id;
  b->len = n;
  this->learned_id_ = b->id;
  this->learn_id_ = 0;
  this->meta_dirty_ = true;
  this->message_ = "„" + b->name + "“ angelernt (" + std::to_string(n) + " Pulse" +
                   (raw.size() > MAX_PULSES ? ", gekürzt)" : ")");
  return false;
}

// ---------------------------------------------------------------- Web
// Die Webserver-Bibliothek unterscheidet sich zwischen ESP32 (ESP-IDF) und ESP8266 (Arduino)
static std::string req_url(AsyncWebServerRequest *r) {
#ifdef USE_ESP32
  char buf[AsyncWebServerRequest::URL_BUF_SIZE];
  StringRef u = r->url_to(buf);
  return std::string(u.c_str(), u.size());
#else
  return std::string(r->url().c_str());
#endif
}
static std::string req_arg(AsyncWebServerRequest *r, const char *name) {
#ifdef USE_ESP32
  return r->arg(name);
#else
  return std::string(r->arg(name).c_str());
#endif
}
static bool req_header_is(AsyncWebServerRequest *r, const char *name, const char *val) {
#ifdef USE_ESP32
  return r->get_header(name).value_or("") == val;
#else
  return r->hasHeader(name) && r->header(name) == val;
#endif
}
static void send_text(AsyncWebServerRequest *r, int code, const char *type, const std::string &body) {
#ifdef USE_ESP32
  auto *res = r->beginResponse(code, type, body);
#else
  auto *res = r->beginResponse(code, type, String(body.c_str()));
#endif
  res->addHeader("Cache-Control", "no-store");
  r->send(res);
}

void IrRemoteUi::start_setup(uint32_t seconds) {
  this->setup_on_ = true;
  this->setup_until_ = millis() + seconds * 1000;
  char tok[17];
  snprintf(tok, sizeof(tok), "%08lx%08lx", (unsigned long) random_uint32(), (unsigned long) random_uint32());
  {
    LockGuard lock(this->mutex_);
    this->pair_token_ = tok;
  }
  ESP_LOGW(TAG, "Einrichtungsmodus für %u Minuten aktiv", (unsigned) (seconds / 60));
  if (!this->logged_ip_.empty())
    this->log_address_(this->logged_ip_);
  LockGuard lock(this->mutex_);
  this->message_ = "Einrichtungsmodus aktiv";
}

bool IrRemoteUi::canHandle(AsyncWebServerRequest *request) const {
  std::string u = req_url(request);
  if (request->method() == HTTP_POST) {
    // Firmware-Upload abfangen, solange kein Einrichtungsmodus aktiv ist (sonst übernimmt OTA)
    if (u == "/update")
      return !this->setup_active();
    return u.rfind("/api/", 0) == 0;
  }
  if (request->method() != HTTP_GET)
    return false;
  return u == "/" || u == "/remote" || u == "/api/state" || u == "/api/config";
}

void IrRemoteUi::handleRequest(AsyncWebServerRequest *request) {
  std::string u = req_url(request);

  if (u == "/update") {
    send_text(request, 403, "text/plain; charset=utf-8",
              "Firmware-Update nur im Einrichtungsmodus: BOOT-Taste am Blaster kurz drücken und erneut versuchen.");
    return;
  }
  if (request->method() == HTTP_POST) {
    // Ändernde Befehle: nur im Einrichtungsmodus und nur mit eigenem Header (fremde Webseiten können ihn nicht setzen)
    if (!this->setup_active()) {
      send_text(request, 403, "application/json", "{\"error\":\"Gesperrt – BOOT-Taste am Blaster drücken\"}");
      return;
    }
    if (!req_header_is(request, "X-IR", "1")) {
      send_text(request, 403, "application/json", "{\"error\":\"Ungültige Anfrage\"}");
      return;
    }
  }
  if (u == "/" || u == "/remote") {
    // Auf dem ESP8266 liegt die Seite im Flash (PROGMEM); beginResponse liest sie von dort
    auto *res = request->beginResponse(200, "text/html; charset=utf-8", reinterpret_cast<const uint8_t *>(INDEX_HTML),
                                       sizeof(INDEX_HTML) - 1);
    res->addHeader("Cache-Control", "no-store");
    request->send(res);
    return;
  }

  int code = 200;
  std::string body;
  {
    LockGuard lock(this->mutex_);
    body = this->api_(u.substr(5), request, code);
  }
  send_text(request, code, "application/json", body);
}

// Läuft im Webserver-Task, Mutex ist gesperrt.
std::string IrRemoteUi::api_(const std::string &path, AsyncWebServerRequest *request, int &code) {
  auto err = [&](const char *msg) {
    code = 400;
    return std::string("{\"error\":\"") + msg + "\"}";
  };

  if (path == "state") {
    if (!this->setup_active()) {
      bool connected = false;
#ifdef USE_MQTT
      connected = mqtt::global_mqtt_client->is_connected();
#endif
      return std::string("{\"locked\":true,\"name\":\"") + json_escape(App.get_name().str()) +
             "\",\"paired\":" + (this->broker_.empty() ? "false" : "true") +
             ",\"connected\":" + (connected ? "true" : "false") + ",\"fw\":\"" IRB_FW_VERSION "\"}";
    }
    return this->state_json_();
  }
  if (path == "dev/add") {
    std::string name = clean_name_(req_arg(request, "name"));
    if (name.empty())
      return err("Name fehlt");
    if (this->devices_.size() >= MAX_DEVICES)
      return err("Maximale Anzahl Geräte erreicht");
    this->devices_.push_back({this->next_id_++, name});
    this->meta_dirty_ = true;
    this->message_ = "Gerät „" + name + "“ angelegt";
    return this->state_json_();
  }
  if (path == "dev/rename") {
    IrDevice *d = this->find_device_(parse_id(req_arg(request, "id")));
    std::string name = clean_name_(req_arg(request, "name"));
    if (d == nullptr || name.empty())
      return err("Ungültig");
    d->name = name;
    this->meta_dirty_ = true;
    return this->state_json_();
  }
  if (path == "dev/del") {
    uint16_t id = parse_id(req_arg(request, "id"));
    IrDevice *d = this->find_device_(id);
    if (d == nullptr)
      return err("Gerät nicht gefunden");
    this->message_ = "Gerät „" + d->name + "“ gelöscht";
    for (auto &b : this->buttons_)
      if (b.dev == id)
        this->erase_queue_.push_back(b.id);
    this->buttons_.erase(std::remove_if(this->buttons_.begin(), this->buttons_.end(),
                                        [id](const IrButton &b) { return b.dev == id; }),
                         this->buttons_.end());
    this->devices_.erase(std::remove_if(this->devices_.begin(), this->devices_.end(),
                                        [id](const IrDevice &x) { return x.id == id; }),
                         this->devices_.end());
    this->meta_dirty_ = true;
    return this->state_json_();
  }
  if (path == "btn/add") {
    uint16_t dev = parse_id(req_arg(request, "dev"));
    std::string name = clean_name_(req_arg(request, "name"));
    if (this->find_device_(dev) == nullptr)
      return err("Gerät nicht gefunden");
    if (name.empty())
      return err("Name fehlt");
    if (this->buttons_.size() >= MAX_BUTTONS)
      return err("Maximale Anzahl Tasten erreicht");
    this->buttons_.push_back({this->next_id_++, dev, name, 0});
    this->meta_dirty_ = true;
    return this->state_json_();
  }
  if (path == "btn/rename") {
    IrButton *b = this->find_button_(parse_id(req_arg(request, "id")));
    std::string name = clean_name_(req_arg(request, "name"));
    if (b == nullptr || name.empty())
      return err("Ungültig");
    b->name = name;
    this->meta_dirty_ = true;
    return this->state_json_();
  }
  if (path == "btn/del") {
    uint16_t id = parse_id(req_arg(request, "id"));
    IrButton *b = this->find_button_(id);
    if (b == nullptr)
      return err("Taste nicht gefunden");
    this->message_ = "Taste „" + b->name + "“ gelöscht";
    if (this->learn_id_ == id)
      this->learn_id_ = 0;
    this->erase_queue_.push_back(id);
    this->buttons_.erase(std::remove_if(this->buttons_.begin(), this->buttons_.end(),
                                        [id](const IrButton &x) { return x.id == id; }),
                         this->buttons_.end());
    this->meta_dirty_ = true;
    return this->state_json_();
  }
  if (path == "btn/move") {
    uint16_t id = parse_id(req_arg(request, "id"));
    int dir = req_arg(request, "dir") == "-1" ? -1 : 1;
    auto it = std::find_if(this->buttons_.begin(), this->buttons_.end(), [id](const IrButton &x) { return x.id == id; });
    if (it == this->buttons_.end())
      return err("Taste nicht gefunden");
    uint16_t dev = it->dev;
    // nächste Taste desselben Geräts in Richtung dir suchen
    if (dir < 0) {
      for (auto j = it; j != this->buttons_.begin();) {
        --j;
        if (j->dev == dev) {
          std::iter_swap(it, j);
          break;
        }
      }
    } else {
      for (auto j = it + 1; j != this->buttons_.end(); ++j) {
        if (j->dev == dev) {
          std::iter_swap(it, j);
          break;
        }
      }
    }
    this->meta_dirty_ = true;
    return this->state_json_();
  }
  if (path == "learn") {
    IrButton *b = this->find_button_(parse_id(req_arg(request, "id")));
    if (b == nullptr)
      return err("Taste nicht gefunden");
    this->learn_id_ = b->id;
    this->learned_id_ = 0;
    this->learn_deadline_ = millis() + LEARN_TIMEOUT_MS;
    this->message_ = "Fernbedienung auf den Empfänger richten und „" + b->name + "“ drücken …";
    return this->state_json_();
  }
  if (path == "learn/cancel") {
    this->learn_id_ = 0;
    this->message_ = "Anlernen abgebrochen";
    return this->state_json_();
  }
  if (path == "send") {
    IrButton *b = this->find_button_(parse_id(req_arg(request, "id")));
    if (b == nullptr)
      return err("Taste nicht gefunden");
    if (b->len == 0)
      return err("Diese Taste ist noch nicht angelernt");
    if (this->send_queue_.size() < 8)
      this->send_queue_.push_back(b->id);
    return "{\"ok\":true}";
  }
  if (path == "config") {
    bool connected = false;
#ifdef USE_MQTT
    connected = mqtt::global_mqtt_client->is_connected();
#endif
    return std::string("{\"name\":\"") + json_escape(App.get_name().str()) + "\",\"broker\":\"" +
           json_escape(this->broker_) + "\",\"connected\":" + (connected ? "true" : "false") +
           ",\"fw\":\"" IRB_FW_VERSION "\",\"ip\":\"" + local_ip() + "\",\"pair\":\"" + json_escape(this->pair_string_()) +
           "\"}";
  }
  if (path == "pair") {
    // Kopplung durch den IR-Hub nach Scan des QR-Codes: Einmal-Code muss stimmen
    std::string tok = req_arg(request, "token");
    if (this->pair_token_.empty() || tok.size() != this->pair_token_.size()) {
      code = 403;
      return "{\"error\":\"Falscher Code\"}";
    }
    uint8_t diff = 0;
    for (size_t i = 0; i < tok.size(); i++)
      diff |= tok[i] ^ this->pair_token_[i];
    if (diff != 0) {
      code = 403;
      return "{\"error\":\"Falscher Code\"}";
    }
    std::string broker = clean_name_(req_arg(request, "broker"));
    std::string pw = req_arg(request, "password");
    if (broker.empty() || pw.empty())
      return err("Server oder Passwort fehlt");
    this->pair_token_.clear();
    this->pending_broker_ = broker;
    this->pending_password_ = pw;
    this->pending_config_ = true;
    this->message_ = "Vom IR-Hub gekoppelt, Blaster startet neu …";
    return std::string("{\"ok\":true,\"name\":\"") + json_escape(App.get_name().str()) + "\"}";
  }
  if (path == "config/set") {
    std::string broker = clean_name_(req_arg(request, "broker"));
    std::string pw = req_arg(request, "password");
    this->pending_broker_ = broker;
    this->pending_password_ = pw;
    this->pending_config_ = true;
    this->message_ = "Gespeichert, Blaster startet neu …";
    return "{\"ok\":true}";
  }
  code = 404;
  return "{\"error\":\"Unbekannt\"}";
}

// Inhalt des QR-Codes: IRB1:<name>:<ip>:<einmal-code>
std::string IrRemoteUi::pair_string_() {
  if (!this->setup_active() || this->pair_token_.empty())
    return "";
  std::string ip = local_ip();
  if (ip.empty())
    return "";
  return "IRB1:" + App.get_name().str() + ":" + ip + ":" + this->pair_token_;
}

std::string IrRemoteUi::state_json_() {
  std::string s = "{\"devices\":[";
  bool first_dev = true;
  for (auto &d : this->devices_) {
    if (!first_dev)
      s += ',';
    first_dev = false;
    s += "{\"id\":" + std::to_string(d.id) + ",\"name\":\"" + json_escape(d.name) + "\",\"buttons\":[";
    bool first_btn = true;
    for (auto &b : this->buttons_) {
      if (b.dev != d.id)
        continue;
      if (!first_btn)
        s += ',';
      first_btn = false;
      s += "{\"id\":" + std::to_string(b.id) + ",\"name\":\"" + json_escape(b.name) + "\",\"n\":" + std::to_string(b.len) +
           "}";
    }
    s += "]}";
  }
  s += "],\"learn\":" + std::to_string(this->learn_id_);
  s += ",\"learned\":" + std::to_string(this->learned_id_);
  s += ",\"rx\":" + std::to_string(this->rx_count_);
  s += ",\"last\":" + std::to_string(this->last_rx_len_);
  s += ",\"setup_left\":" + std::to_string(this->setup_active() ? (this->setup_until_ - millis()) / 1000 : 0);
  s += ",\"fw\":\"" IRB_FW_VERSION "\"";
  s += ",\"msg\":\"" + json_escape(this->message_) + "\"}";
  return s;
}

// ---------------------------------------------------------------- Speicher (NVS)
static void put16(std::vector<uint8_t> &v, uint16_t x) {
  v.push_back(x & 0xFF);
  v.push_back(x >> 8);
}

static void put_str(std::vector<uint8_t> &v, const std::string &s) {
  uint8_t n = std::min<size_t>(s.size(), 255);
  v.push_back(n);
  v.insert(v.end(), s.begin(), s.begin() + n);
}

void IrRemoteUi::save_meta_() {
  std::vector<uint8_t> blob;
  {
    LockGuard lock(this->mutex_);
    blob.push_back(1);  // Version
    put16(blob, this->next_id_);
    blob.push_back(static_cast<uint8_t>(this->devices_.size()));
    for (auto &d : this->devices_) {
      put16(blob, d.id);
      put_str(blob, d.name);
    }
    put16(blob, this->buttons_.size());
    for (auto &b : this->buttons_) {
      put16(blob, b.id);
      put16(blob, b.dev);
      put16(blob, b.len);
      put_str(blob, b.name);
    }
  }
  if (!kv_write("meta", blob.data(), blob.size()))
    ESP_LOGE(TAG, "Speichern fehlgeschlagen");
}

void IrRemoteUi::save_code_(uint16_t id, const std::vector<int16_t> &code) {
  char key[12];
  snprintf(key, sizeof(key), "c%u", (unsigned) id);
  if (!kv_write(key, code.data(), code.size() * sizeof(int16_t))) {
    ESP_LOGE(TAG, "Code speichern fehlgeschlagen");
    LockGuard lock(this->mutex_);
    this->message_ = "Fehler: Speicher voll?";
  }
}

bool IrRemoteUi::load_code_(uint16_t id, std::vector<int32_t> &out) {
  char key[12];
  snprintf(key, sizeof(key), "c%u", (unsigned) id);
  std::vector<uint8_t> raw;
  if (!kv_read(key, raw) || raw.size() < 2)
    return false;
  out.resize(raw.size() / 2);
  for (size_t i = 0; i < out.size(); i++)
    out[i] = static_cast<int16_t>(raw[2 * i] | (raw[2 * i + 1] << 8));
  return true;
}

void IrRemoteUi::erase_code_(uint16_t id) {
  char key[12];
  snprintf(key, sizeof(key), "c%u", (unsigned) id);
  kv_erase(key);
}

void IrRemoteUi::load_() {
  std::vector<uint8_t> blob;
  if (!kv_read("meta", blob))
    return;  // noch nichts gespeichert
  if (blob.size() < 6 || blob[0] != 1)
    return;

  size_t p = 1;
  auto ok = [&](size_t n) { return p + n <= blob.size(); };
  auto get16 = [&]() {
    uint16_t v = blob[p] | (blob[p + 1] << 8);
    p += 2;
    return v;
  };
  auto get_str = [&](std::string &s) {
    if (!ok(1))
      return false;
    uint8_t n = blob[p++];
    if (!ok(n))
      return false;
    s.assign(reinterpret_cast<const char *>(&blob[p]), n);
    p += n;
    return true;
  };

  this->next_id_ = get16();
  uint8_t ndev = blob[p++];
  for (uint8_t i = 0; i < ndev; i++) {
    if (!ok(2))
      return;
    IrDevice d;
    d.id = get16();
    if (!get_str(d.name))
      return;
    this->devices_.push_back(d);
  }
  if (!ok(2))
    return;
  uint16_t nbtn = get16();
  for (uint16_t i = 0; i < nbtn; i++) {
    if (!ok(6))
      return;
    IrButton b;
    b.id = get16();
    b.dev = get16();
    b.len = get16();
    if (!get_str(b.name))
      return;
    this->buttons_.push_back(b);
  }
  ESP_LOGI(TAG, "Geladen: %u Geräte, %u Tasten", (unsigned) this->devices_.size(), (unsigned) this->buttons_.size());
}

std::string IrRemoteUi::nvs_get_str_(const char *key) { return kv_get_str(key); }

void IrRemoteUi::nvs_set_str_(const char *key, const std::string &val) { kv_set_str(key, val); }

#ifdef USE_MQTT
void IrRemoteUi::mqtt_setup_() {
  auto *m = mqtt::global_mqtt_client;
  this->topic_base_ = App.get_name().str();
  // Jeder Blaster hat einen eigenen Zugang: Benutzer = Client-ID = Gerätename
  m->set_client_id(this->topic_base_);
  m->set_username(this->topic_base_);
  if (!this->broker_.empty()) {
    std::string host = this->broker_;
    size_t colon = host.rfind(':');
    if (colon != std::string::npos && host.find(']') == std::string::npos) {
      long port = strtol(host.c_str() + colon + 1, nullptr, 10);
      if (port > 0 && port < 65536)
        m->set_broker_port(static_cast<uint16_t>(port));
      host = host.substr(0, colon);
    }
    m->set_broker_address(host);
  }
  std::string pw = this->nvs_get_str_("mqttpw");
  if (!pw.empty())
    m->set_password(pw);
  ESP_LOGI(TAG, "Server: %s, Topics: %s/...", this->broker_.empty() ? "(nicht eingerichtet)" : this->broker_.c_str(),
           this->topic_base_.c_str());

  m->subscribe(this->topic_base_ + "/send",
               [this](const std::string &topic, const std::string &payload) { this->mqtt_send_(payload); }, 0);
  m->subscribe(this->topic_base_ + "/learn", [this](const std::string &topic, const std::string &payload) {
    long s = strtol(payload.c_str(), nullptr, 10);
    if (s <= 0) {
      this->mqtt_learn_until_ = 0;
      return;
    }
    if (s > 120)
      s = 120;
    this->mqtt_learn_until_ = millis() + s * 1000;
    LockGuard lock(this->mutex_);
    this->message_ = "Server wartet auf ein Signal zum Anlernen …";
  }, 1);
  // Firmware-Update: "<md5>;<url>" – die Datei liegt beim IR-Hub, der MD5-Wert wird beim Schreiben geprüft
  m->subscribe(this->topic_base_ + "/ota", [this](const std::string &topic, const std::string &payload) {
    size_t semi = payload.find(';');
    if (semi == std::string::npos || this->pending_ota_)
      return;
    std::string md5 = payload.substr(0, semi), url = payload.substr(semi + 1);
    if (!valid_md5(md5) || url.size() > 200 || (url.rfind("http://", 0) != 0 && url.rfind("https://", 0) != 0))
      return;
    this->ota_md5_ = md5;
    this->ota_url_ = url;
    this->pending_ota_ = true;
  }, 1);
  // Umbenennen: "<neuer-name>;<neues-passwort>" – danach Neustart mit neuem Namen im Netzwerk
  m->subscribe(this->topic_base_ + "/rename", [this](const std::string &topic, const std::string &payload) {
    size_t semi = payload.find(';');
    if (semi == std::string::npos)
      return;
    std::string n = payload.substr(0, semi), pw = payload.substr(semi + 1);
    if (!valid_devname(n) || pw.size() < 12 || pw.size() > 64)
      return;
    this->rename_name_ = n;
    this->rename_pw_ = pw;
    this->pending_rename_ = true;
  }, 1);
}

void IrRemoteUi::publish_info_(const char *ota_state) {
  int rssi = 0;
#ifdef USE_WIFI
  rssi = wifi::global_wifi_component->wifi_rssi();
#endif
  std::string p = std::string("{\"fw\":\"" IRB_FW_VERSION "\",\"chip\":\"" IRB_CHIP "\",\"ip\":\"") + local_ip() + "\",\"rssi\":" +
                  std::to_string(rssi) + ",\"ota\":\"" + ota_state + "\"}";
  mqtt::global_mqtt_client->publish(this->topic_base_ + "/info", p, 1, true);
}

// Format: "<träger>;<puls>,<puls>,..."  (µs, positiv = an, negativ = aus)
void IrRemoteUi::mqtt_send_(const std::string &payload) {
  size_t semi = payload.find(';');
  uint32_t carrier = this->carrier_;
  const char *p = payload.c_str();
  if (semi != std::string::npos) {
    long c = strtol(payload.c_str(), nullptr, 10);
    if (c >= 20000 && c <= 60000)
      carrier = c;
    p = payload.c_str() + semi + 1;
  }
  std::vector<int32_t> raw;
  raw.reserve(256);
  while (*p && raw.size() < 1000) {
    char *end;
    long v = strtol(p, &end, 10);
    if (end == p)
      break;
    raw.push_back(v);
    p = end;
    while (*p == ',' || *p == ' ')
      p++;
  }
  if (raw.size() < 2)
    return;
  auto call = this->tx_->transmit();
  call.get_data()->set_carrier_frequency(carrier);
  call.get_data()->set_data(raw);
  call.perform();
  LockGuard lock(this->mutex_);
  this->message_ = "Befehl vom Server gesendet";
}
#endif

}  // namespace esphome::ir_remote_ui
