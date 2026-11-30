#pragma once

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <cstring>

namespace esphome::jarvis_voice {

// The caller serializes all access across the I2S callback and ESPHome main loop.
// To start streaming, preserve the read cursor and switch from rolling to lossless writes.
class MicBuffer {
 public:
  static constexpr size_t PREROLL_BYTES = 16000 * 2 * 240 / 1000;

  void attach(uint8_t *storage, size_t capacity) {
    storage_ = storage;
    capacity_ = capacity;
  }

  bool muted() const { return muted_; }

  void set_muted(bool muted) {
    muted_ = muted;
    if (muted) {
      end();
      if (storage_) std::fill_n(storage_, capacity_, 0);
    }
  }

  bool begin() {
    if (muted_ || !storage_) return false;
    live_ = true;
    return true;
  }

  void end() {
    live_ = false;
    read_ = 0;
    length_ = 0;
  }

  bool append(const uint8_t *raw, size_t raw_size, float gain, bool &speaking) {
    speaking = false;
    if (muted_ || !storage_ || raw_size < 8) return true;
    // Voice PE delivers two little-endian 32-bit samples per frame. The first is XMOS AEC.
    size_t frames = raw_size / 8;
    if (!live_) {
      const size_t limit = std::min(PREROLL_BYTES, capacity_);
      const size_t use = std::min(frames, limit / 2);
      raw += (frames - use) * 8;
      frames = use;
      if (length_ + frames * 2 > limit) {
        size_t discard = length_ + frames * 2 - limit;
        read_ = (read_ + discard) % capacity_;
        length_ -= discard;
      }
    } else if (frames * 2 > capacity_ - length_) {
      return false;  // The app must see the overrun instead of a truncated command.
    }
    size_t write = (read_ + length_) % capacity_;
    const float scale = gain / 65536.0f;
    int64_t squares = 0;
    for (size_t i = 0; i < frames; ++i) {
      int32_t input;
      std::memcpy(&input, raw + i * 8, sizeof(input));
      auto sample = static_cast<int16_t>(std::clamp(input * scale, -32768.0f, 32767.0f));
      storage_[write++] = uint8_t(sample);
      storage_[write++] = uint8_t(uint16_t(sample) >> 8);
      if (write == capacity_) write = 0;
      squares += int32_t(sample) * sample;
    }
    length_ += frames * 2;
    speaking = live_ && frames && squares > int64_t(frames) * 160 * 160;
    return true;
  }

  bool take(uint8_t *dst, size_t count) {
    if (!live_ || muted_ || count > length_) return false;
    const size_t first = std::min(count, capacity_ - read_);
    std::memcpy(dst, storage_ + read_, first);
    std::memcpy(dst + first, storage_, count - first);
    read_ = (read_ + count) % capacity_;
    length_ -= count;
    return true;
  }

 private:
  uint8_t *storage_{};
  size_t capacity_{}, read_{}, length_{};
  bool live_{}, muted_{};
};

}  // namespace esphome::jarvis_voice
