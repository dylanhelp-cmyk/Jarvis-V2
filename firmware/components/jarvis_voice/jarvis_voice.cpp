#include "jarvis_voice.h"

#include "esphome/components/api/api_server.h"
#include "esphome/components/json/json_util.h"
#include "esphome/components/network/util.h"
#include "esphome/components/sha256/sha256.h"
#include "esphome/core/application.h"
#include "esphome/core/log.h"
#include <esp_random.h>
#include <esp_timer.h>
#include <nvs.h>
#include <algorithm>
#include <cmath>
#include <cstring>

namespace esphome::jarvis_voice {
namespace {
constexpr size_t MIC_CAPACITY = 32000 * 2;  // Two seconds during a local transport stall.
constexpr size_t OUTPUT_CAPACITY = 32000 * 3;
constexpr size_t CACHE_LIMIT = 256000;
constexpr size_t FRAME = 640;
constexpr int CONNECT = -1, DISCONNECT = -2, TEXT = 1, BINARY = 2;
constexpr char TAG[] = "jarvis_voice";

bool valid_pairing(const std::string &url, const std::string &ca, const std::string &token) {
  const size_t path = url.find('/', 6);
  return url.starts_with("wss://") && path != std::string::npos && path > 6 &&
         url.substr(path) == "/device" && url.size() <= 300 &&
         url.find_first_of("@?#\r\n\t ") == std::string::npos &&
         ca.starts_with("-----BEGIN CERTIFICATE-----") && ca.size() <= 4096 &&
         ca.find("-----END CERTIFICATE-----") != std::string::npos &&
         token.size() >= 16 && token.size() <= 256 &&
         std::all_of(token.begin(), token.end(), [](unsigned char c) { return c >= 33 && c <= 126; });
}

std::string read_string(nvs_handle_t h, const char *key, size_t limit) {
  size_t size = 0;
  if (nvs_get_str(h, key, nullptr, &size) != ESP_OK || size == 0 || size > limit + 1) return {};
  std::string str(size, '\0');
  if (nvs_get_str(h, key, str.data(), &size) != ESP_OK) return {};
  str.resize(size - 1);
  return str;
}

bool audible(const uint8_t *pcm, size_t length, int rms) {
  if (length < 2) return false;
  int64_t squares = 0;
  for (size_t i = 0; i + 1 < length; i += 2) {
    const int s = static_cast<int16_t>(pcm[i] | (pcm[i + 1] << 8));
    squares += s * s;
  }
  return squares > int64_t(rms) * rms * int64_t(length / 2);
}
}  // namespace

void JarvisVoice::set_devices(microphone::Microphone *mic, speaker::Speaker *speaker, media_player::MediaPlayer *player) {
  mic_ = mic;
  speaker_ = speaker;
  player_ = player;
}

void JarvisVoice::setup() {
  noise_key_at_boot_ = api::global_api_server->get_noise_ctx().has_psk();
  // NVS commits one blob containing all three values, so a reboot cannot combine old and new credentials.
  nvs_handle_t h;
  if (nvs_open("jarvis_v2", NVS_READONLY, &h) == ESP_OK) {
    auto saved = read_string(h, "pairing", 5200);
    nvs_close(h);
    json::parse_json(saved, [this](JsonObject obj) {
      std::string u = obj["url"] | "", c = obj["ca"] | "", t = obj["token"] | "";
      if (!valid_pairing(u, c, t)) return false;
      endpoint_ = std::move(u);
      ca_ = std::move(c);
      token_ = std::move(t);
      return true;
    });
  }
  mic_ring_.resize(MIC_CAPACITY);
  mic_->add_data_callback([this](const auto &raw) { capture(raw); });
  speaker_->add_audio_output_callback([this](uint32_t n, int64_t timestamp) { rendered(n, timestamp); });
  speaker_->set_audio_stream_info(audio::AudioStreamInfo(16, 1, 16000));
}

bool JarvisVoice::pair(const std::string &endpoint, const std::string &ca, const std::string &token) {
  if (!noise_key_at_boot_ || !valid_pairing(endpoint, ca, token)) return false;
  auto saved = json::build_json([&](JsonObject obj) {
    obj["url"] = endpoint;
    obj["ca"] = ca;
    obj["token"] = token;
  });
  nvs_handle_t h;
  if (nvs_open("jarvis_v2", NVS_READWRITE, &h) != ESP_OK) return false;
  bool ok = nvs_set_str(h, "pairing", saved.c_str()) == ESP_OK && nvs_commit(h) == ESP_OK;
  nvs_close(h);
  if (!ok) return false;
  if (active()) end_local("repaired");
  drop_socket();
  endpoint_ = endpoint;
  ca_ = ca;
  token_ = token;
  retry_ms_ = millis();
  return true;
}

void JarvisVoice::start_socket() {
  auth_header_ = "Authorization: Bearer " + token_ + "\r\n";
  esp_websocket_client_config_t cfg{};
  cfg.uri = endpoint_.c_str();
  cfg.cert_pem = ca_.c_str();
  cfg.headers = auth_header_.c_str();
  cfg.disable_auto_reconnect = true;
  cfg.buffer_size = 4096;
  cfg.task_stack = 8192;
  cfg.network_timeout_ms = 3000;
  cfg.ping_interval_sec = 12;
  ws_ = esp_websocket_client_init(&cfg);
  if (!ws_ || esp_websocket_register_events(ws_, WEBSOCKET_EVENT_ANY, ws_event, this) != ESP_OK ||
      esp_websocket_client_start(ws_) != ESP_OK) {
    drop_socket();
  }
}

void JarvisVoice::drop_socket() {
  connected_ = false;
  if (ws_) {
    esp_websocket_client_destroy(ws_);  // Joins its event task before releasing callback-owned buffers.
    ws_ = nullptr;
  }
  std::lock_guard<std::mutex> lock(receive_mutex_);
  incoming_.clear();
  incoming_bytes_ = 0;
  fragment_.clear();
  fragment_opcode_ = 0;
  pending_.clear();
  pending_size_ = 0;
  pending_hash_.clear();
  retry_ms_ = millis() + 2000;
}

void JarvisVoice::ws_event(void *arg, esp_event_base_t, int32_t event, void *data) {
  static_cast<JarvisVoice *>(arg)->receive(event, static_cast<esp_websocket_event_data_t *>(data));
}

void JarvisVoice::receive(int32_t event, const esp_websocket_event_data_t *data) {
  std::lock_guard<std::mutex> lock(receive_mutex_);
  if (incoming_.size() > 320 || incoming_bytes_ > CACHE_LIMIT + 16000) {
    fault_.store(true);
    return;
  }
  if (event == WEBSOCKET_EVENT_CONNECTED) incoming_.push_back({CONNECT, {}});
  if (event == WEBSOCKET_EVENT_DISCONNECTED || event == WEBSOCKET_EVENT_CLOSED || event == WEBSOCKET_EVENT_FINISH)
    incoming_.push_back({DISCONNECT, {}});
  if (event != WEBSOCKET_EVENT_DATA || !data || data->op_code > 2 || data->data_len < 0) return;
  if (data->payload_offset == 0 && data->op_code != 0) {
    fragment_opcode_ = data->op_code;
    fragment_.clear();
  }
  if (!fragment_opcode_ || fragment_.size() + size_t(data->data_len) > CACHE_LIMIT + 5) {
    fault_.store(true);
    return;
  }
  if (data->data_len) fragment_.insert(fragment_.end(), data->data_ptr, data->data_ptr + data->data_len);
  if (data->fin && data->payload_offset + data->data_len == data->payload_len) {
    incoming_bytes_ += fragment_.size();
    incoming_.push_back({fragment_opcode_, std::move(fragment_)});
    fragment_opcode_ = 0;
  }
}

bool JarvisVoice::send_text(const std::string &text) {
  if (!ws_ || !connected_) return false;
  if (esp_websocket_client_send_text(ws_, text.data(), text.size(), pdMS_TO_TICKS(100)) != int(text.size())) {
    fault_.store(true);
    return false;
  }
  return true;
}

void JarvisVoice::handle(Packet &packet) {
  if (packet.kind == CONNECT) {
    connected_ = true;
    char mac[MAC_ADDRESS_PRETTY_BUFFER_SIZE];
    get_mac_address_pretty_into_buffer(mac);
    auto hello = json::build_json([&](JsonObject obj) {
      obj["type"] = "hello"; obj["version"] = 1; obj["mac"] = mac; obj["cache_sha256"] = cache_hash_;
    });
    send_text(hello.c_str());
  } else if (packet.kind == DISCONNECT) {
    if (active()) reset_session("unavailable", false);
    drop_socket();
  } else if (packet.kind == TEXT) {
    control(packet.data);
  } else if (packet.kind == BINARY && packet.data.size() > 5) {
    auto &bytes = packet.data;
    const uint32_t sid = uint32_t(bytes[1]) << 24 | uint32_t(bytes[2]) << 16 | uint32_t(bytes[3]) << 8 | bytes[4];
    const size_t count = bytes.size() - 5;
    if (bytes[0] == 3 && !sid && !active() && pending_size_ && count <= pending_size_ - pending_.size()) {
      pending_.insert(pending_.end(), bytes.begin() + 5, bytes.end());
    } else if (bytes[0] == 2 && sid && sid == sid_) {
      if (count % 2 || count > OUTPUT_CAPACITY - output_bytes_) {
        reset_session("overrun", true);
        return;
      }
      output_bytes_ += count;
      output_.emplace_back(bytes.begin() + 5, bytes.end());
    }
  }
}

void JarvisVoice::control(const Bytes &data) {
  json::parse_json(data.data(), data.size(), [this](JsonObject obj) {
    const auto type = obj["type"].as<std::string>();
    const uint32_t sid = obj["sid"] | 0U;
    if (type == "config") {
      if (obj["mic_gain"].is<float>()) mic_gain_.store(std::clamp(obj["mic_gain"].as<float>(), 0.125f, 64.0f));
      if (obj["volume"].is<float>()) player_->make_call().set_volume(std::clamp(obj["volume"].as<float>(), 0.0f, 1.0f)).perform();
    } else if (type == "cache_begin" && !active()) {
      pending_size_ = obj["size"] | 0U;
      pending_hash_ = obj["sha256"].as<std::string>();
      pending_.clear();
      if (pending_size_ > CACHE_LIMIT || pending_size_ % 2 || pending_hash_.size() != 64) pending_size_ = 0;
      pending_.reserve(pending_size_);
    } else if (type == "cache_end") {
      bool ok = !active() && pending_size_ && pending_.size() == pending_size_ && pending_hash_ == (obj["sha256"] | "");
      if (ok) {
        sha256::SHA256 hash;
        hash.init(); hash.add(pending_.data(), pending_.size()); hash.calculate();
        ok = hash.equals_hex(pending_hash_.c_str());
      }
      if (ok) {
        cache_.swap(pending_);
        cache_hash_ = pending_hash_;
        send_text("{\"type\":\"cache_ack\",\"sha256\":\"" + cache_hash_ + "\"}");
      } else {
        send_text("{\"type\":\"error\",\"reason\":\"cache_incomplete\"}");
      }
      pending_size_ = 0; pending_hash_.clear(); pending_.clear();
    } else if (active() && sid == sid_) {
      if (type == "ready") ready_ = true;
      if (type == "end") reset_session(obj["reason"] | "dismissed", false);
    }
    return true;
  });
}

void JarvisVoice::set_phase(int phase) {
  if (phase == phase_) return;
  phase_ = phase;
  phase_changed.call(phase);
}

void JarvisVoice::set_clip(Clip clip, bool greeting) {
  clip_ = clip; clip_offset_ = 0; clip_greeting_ = greeting;
}

void JarvisVoice::wake() {
  if (active() || mic_->get_mute_state()) return;
  if (!connected_) {
    set_phase(11);
    set_clip(unavailable_, false);
    return;
  }
  do { sid_ = esp_random(); } while (!sid_);
  {
    std::lock_guard<std::mutex> lock(render_mutex_);
    wake_us_ = esp_timer_get_time();
    greeting_ms_ = -1; last_audible_ms_ = 0;
  }
  last_speech_ms_.store(0);
  activity_ms_ = 0; old_playing_ = false; old_speaking_ = false; ready_ = false;
  pending_size_ = 0; pending_hash_.clear(); pending_.clear();
  capture_sid_.store(sid_);
  mic_->start();
  set_clip(cache_.empty() ? fallback_ : Clip{cache_.data(), cache_.size()}, true);
  set_phase(2);
  send_text("{\"type\":\"wake\",\"sid\":" + std::to_string(sid_) + "}");
  pump_speaker();
}

void JarvisVoice::end_local(const char *reason) {
  if (active()) reset_session(reason, true);
}

void JarvisVoice::reset_session(const char *reason, bool notify) {
  capture_sid_.store(0);
  if (notify) {
    auto msg = json::build_json([&](JsonObject obj) {
      obj["type"] = "end"; obj["sid"] = sid_; obj["reason"] = reason;
    });
    send_text(msg.c_str());
  }
  mic_->stop();
  sid_ = 0; ready_ = false;
  {
    std::lock_guard<std::mutex> lock(mic_mutex_);
    mic_length_ = mic_read_ = 0;
  }
  output_.clear(); output_offset_ = output_bytes_ = 0;
  clip_ = {};
  wait_for_stop_ = true;
  speaker_->stop();
  {
    std::lock_guard<std::mutex> lock(render_mutex_);
    spans_.clear(); wake_us_ = 0;
  }
  const bool failed = strcmp(reason, "overrun") == 0 || strcmp(reason, "unavailable") == 0;
  if (failed) set_clip(unavailable_, false);
  set_phase(failed ? 11 : 1);
}

void JarvisVoice::capture(const std::vector<uint8_t> &raw) {
  const uint32_t sid = capture_sid_.load();
  if (!sid) return;
  const size_t frames = raw.size() / 8;  // Stock dual-channel I2S, signed 32-bit, channel 0 is the AEC tap.
  const float gain = mic_gain_.load() / 65536.0f;
  int64_t energy = 0;
  std::lock_guard<std::mutex> lock(mic_mutex_);
  if (sid != capture_sid_.load()) return;
  if (frames * 2 > MIC_CAPACITY - mic_length_) {
    fault_.store(true);
    return;
  }
  size_t dst = (mic_read_ + mic_length_) % MIC_CAPACITY;
  for (size_t i = 0; i < frames; ++i) {
    int32_t input;
    memcpy(&input, raw.data() + i * 8, sizeof(input));
    const auto sample = static_cast<int16_t>(std::clamp(input * gain, -32768.0f, 32767.0f));
    mic_ring_[dst++] = uint8_t(sample);
    mic_ring_[dst++] = uint8_t(uint16_t(sample) >> 8);
    if (dst == MIC_CAPACITY) dst = 0;
    energy += int32_t(sample) * sample;
  }
  mic_length_ += frames * 2;
  // Activity only controls the idle timer. Every captured sample passes through, including silence.
  if (frames && energy > int64_t(frames) * 160 * 160) last_speech_ms_.store(millis());
}

void JarvisVoice::pump_microphone() {
  uint8_t frame[5 + FRAME] = {1, uint8_t(sid_ >> 24), uint8_t(sid_ >> 16), uint8_t(sid_ >> 8), uint8_t(sid_)};
  for (unsigned i = 0; i < 8 && active(); ++i) {
    {
      std::lock_guard<std::mutex> lock(mic_mutex_);
      if (mic_length_ < FRAME) return;
      const size_t first = std::min(FRAME, MIC_CAPACITY - mic_read_);
      memcpy(frame + 5, mic_ring_.data() + mic_read_, first);
      memcpy(frame + 5 + first, mic_ring_.data(), FRAME - first);
      mic_read_ = (mic_read_ + FRAME) % MIC_CAPACITY;
      mic_length_ -= FRAME;
    }
    if (esp_websocket_client_send_bin(ws_, reinterpret_cast<char *>(frame), sizeof(frame), pdMS_TO_TICKS(100)) != sizeof(frame)) {
      fault_.store(true);
      return;
    }
  }
}

void JarvisVoice::pump_speaker() {
  if (wait_for_stop_) {
    if (!speaker_->is_stopped()) return;
    wait_for_stop_ = false;
  }
  for (unsigned i = 0; i < 8; ++i) {
    bool local = clip_.data && clip_offset_ < clip_.size;
    if (!local && output_.empty()) return;
    auto *bytes = local ? clip_.data + clip_offset_ : output_.front().data() + output_offset_;
    size_t count = std::min(FRAME, local ? clip_.size - clip_offset_ : output_.front().size() - output_offset_);
    size_t accepted;
    {
      std::lock_guard<std::mutex> lock(render_mutex_);
      accepted = speaker_->play(bytes, count, 0);
      if (!accepted) return;
      spans_.push_back({static_cast<uint32_t>(accepted / 2), audible(bytes, accepted, 45), local && clip_greeting_});
    }
    if (local) {
      clip_offset_ += accepted;
      if (clip_offset_ == clip_.size) clip_ = {};
    } else {
      output_offset_ += accepted;
      output_bytes_ -= accepted;
      if (output_offset_ == output_.front().size()) {
        output_.pop_front();
        output_offset_ = 0;
      }
    }
  }
}

void JarvisVoice::rendered(uint32_t frames, int64_t timestamp_us) {
  std::lock_guard<std::mutex> lock(render_mutex_);
  while (frames && !spans_.empty()) {
    auto &span = spans_.front();
    const auto used = std::min(frames, span.samples);
    if (span.audible) {
      last_audible_ms_ = millis();
      if (span.greeting && greeting_ms_ < 0 && wake_us_ && timestamp_us >= wake_us_)
        greeting_ms_ = static_cast<int32_t>((timestamp_us - wake_us_) / 1000);
    }
    frames -= used;
    span.samples -= used;
    if (!span.samples) spans_.pop_front();
  }
}

void JarvisVoice::report_activity() {
  const uint32_t now = millis();
  const uint32_t last_speech = last_speech_ms_.load();
  bool speaking = last_speech && now - last_speech < 160;
  int32_t greeting_ms;
  bool playing;
  {
    std::lock_guard<std::mutex> lock(render_mutex_);
    playing = last_audible_ms_ && now - last_audible_ms_ < 140;
    greeting_ms = greeting_ms_;
  }
  set_phase(playing ? 5 : (ready_ ? 3 : 2));
  if (activity_ms_ && now - activity_ms_ < 230 && speaking == old_speaking_ && playing == old_playing_) return;
  auto event = json::build_json([&](JsonObject obj) {
    obj["type"] = "activity"; obj["sid"] = sid_; obj["speaking"] = speaking; obj["playing"] = playing;
    if (greeting_ms >= 0) obj["greeting_ms"] = greeting_ms;
  });
  send_text(event.c_str());
  activity_ms_ = now; old_speaking_ = speaking; old_playing_ = playing;
}

void JarvisVoice::loop() {
  // Fresh provisioning starts with ESPHome's first-use API onboarding. A reboot closes every old
  // plaintext client before enabling the pairing action, including clients which ignored disconnect.
  if (!noise_key_at_boot_ && api::global_api_server->get_noise_ctx().has_psk()) {
    App.safe_reboot();
    return;
  }
  if (fault_.exchange(false)) {
    if (active()) reset_session("overrun", true);
    drop_socket();
  }
  if (!ws_ && !endpoint_.empty() && network::is_connected() && int32_t(millis() - retry_ms_) >= 0)
    start_socket();
  std::deque<Packet> queue;
  {
    std::lock_guard<std::mutex> lock(receive_mutex_);
    incoming_.swap(queue);
    incoming_bytes_ = 0;
  }
  for (auto &packet : queue) {
    handle(packet);
    if (!ws_) break;
  }
  if (active()) {
    pump_microphone();
    report_activity();
  }
  pump_speaker();
  if (!active() && phase_ == 11 && !clip_.data && !speaker_->has_buffered_data()) set_phase(1);
}
}  // namespace esphome::jarvis_voice
