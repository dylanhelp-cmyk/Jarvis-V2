#pragma once

#include "esphome/core/automation.h"
#include "esphome/core/component.h"
#include "esphome/components/media_player/media_player.h"
#include "esphome/components/microphone/microphone.h"
#include "esphome/components/speaker/speaker.h"
#include "mic_buffer.h"
#include <esp_websocket_client.h>
#include <atomic>
#include <deque>
#include <mutex>

namespace esphome::jarvis_voice {

// Every instance uses the same ESPHome external-memory preference. State this explicitly for
// libstdc++'s allocator comparison when atomically swapping verified greeting buffers.
template<typename T> struct AudioAllocator : ExternalRAMAllocator<T> {
  using is_always_equal = std::true_type;
  template<typename U> bool operator==(const AudioAllocator<U> &) const { return true; }
};
using Bytes = std::vector<uint8_t, AudioAllocator<uint8_t>>;

class JarvisVoice : public Component {
 public:
  void set_devices(microphone::Microphone *mic, speaker::Speaker *speaker, media_player::MediaPlayer *player);
  void set_greeting(const uint8_t *p, size_t n) { fallback_ = {p, n}; }
  void set_error(const uint8_t *p, size_t n) { unavailable_ = {p, n}; }
  void setup() override;
  float get_setup_priority() const override { return setup_priority::LATE; }
  void loop() override;
  bool pair(const std::string &endpoint, const std::string &ca, const std::string &token);
  bool active() const { return sid_ != 0; }
  void wake();
  void end_local(const char *reason);
  void set_muted(bool muted);
  CallbackManager<void(int)> phase_changed;

 private:
  struct Clip { const uint8_t *data{}; size_t size{}; };
  struct Packet { int kind; Bytes data; };
  struct RenderSpan { uint32_t samples; bool audible; bool greeting; };
  static void ws_event(void *arg, esp_event_base_t, int32_t id, void *event);
  void receive(int32_t event, const esp_websocket_event_data_t *data);
  void handle(Packet &packet);
  void control(const Bytes &data);
  void start_socket();
  void drop_socket();
  void reset_session(const char *reason, bool notify);
  bool send_text(const std::string &text);
  void capture(const std::vector<uint8_t> &raw);
  void pump_microphone();
  void pump_speaker();
  void rendered(uint32_t frames, int64_t timestamp_us);
  void report_activity();
  void report_volume();
  void set_phase(int phase);
  void set_clip(Clip clip, bool greeting);

  microphone::Microphone *mic_{};
  speaker::Speaker *speaker_{};
  media_player::MediaPlayer *player_{};
  std::string endpoint_, ca_, token_, auth_header_;
  esp_websocket_client_handle_t ws_{};
  uint32_t retry_ms_{};
  bool connected_{};
  uint32_t volume_request_{};
  float reported_volume_{-1.0f};
  bool reported_mute_{};
  std::atomic<bool> fault_{false};
  std::mutex receive_mutex_;
  std::deque<Packet> incoming_;
  size_t incoming_bytes_{};
  Bytes fragment_;
  int fragment_opcode_{};
  uint32_t sid_{};
  std::atomic<float> mic_gain_{4.0f};
  std::atomic<uint32_t> last_speech_ms_{};
  std::mutex mic_mutex_;
  Bytes mic_ring_;
  MicBuffer capture_buffer_;
  std::deque<Bytes> output_;
  size_t output_bytes_{}, output_offset_{};
  Clip fallback_{}, unavailable_{}, clip_{};
  size_t clip_offset_{};
  bool clip_greeting_{};
  Bytes cache_, pending_;
  size_t pending_size_{};
  std::string cache_hash_, pending_hash_;
  std::mutex render_mutex_;
  std::deque<RenderSpan> spans_;
  int64_t wake_us_{};
  int32_t greeting_ms_{-1};
  uint32_t last_audible_ms_{}, activity_ms_{};
  bool old_playing_{}, old_speaking_{}, ready_{}, wait_for_stop_{};
  bool noise_key_at_boot_{};
  int phase_{-1};
};

class PhaseTrigger : public Trigger<int> {
 public:
  explicit PhaseTrigger(JarvisVoice *voice) {
    voice->phase_changed.add([this](int phase) { this->trigger(phase); });
  }
};
}  // namespace esphome::jarvis_voice
