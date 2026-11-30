#include "../components/jarvis_voice/mic_buffer.h"
#include <array>
#include <cassert>

using esphome::jarvis_voice::MicBuffer;

static void add_sample(MicBuffer &ring, int16_t mic, bool expected = true) {
  const int32_t stereo[] = {int32_t(mic) * 65536, 0x7fffffff};
  bool speaking = false;
  assert(ring.append(reinterpret_cast<const uint8_t *>(stereo), sizeof(stereo), 1.0f, speaking) == expected);
}

static int16_t read_sample(MicBuffer &ring) {
  uint8_t pcm[2];
  assert(ring.take(pcm, 2));
  return static_cast<int16_t>(pcm[0] | (uint16_t(pcm[1]) << 8));
}

int main() {
  static_assert(MicBuffer::PREROLL_BYTES == 7680);
  std::array<uint8_t, 8192> memory{};
  uint8_t out[2]{};
  MicBuffer ring;
  ring.attach(memory.data(), memory.size());

  // Feed more than two revolutions of stereo capture while idle.
  for (int i = 0; i < 10000; ++i) add_sample(ring, i);
  assert(!ring.take(out, sizeof(out)));
  assert(ring.begin());
  for (int i = 10000; i < 10100; ++i) add_sample(ring, i);
  // The final idle samples precede the first live sample, exactly once and in order.
  for (int i = 10000 - 3840; i < 10100; ++i) assert(read_sample(ring) == i);
  assert(!ring.take(out, sizeof(out)));

  ring.end();
  add_sample(ring, 123);
  ring.set_muted(true);
  for (uint8_t byte : memory) assert(byte == 0);
  add_sample(ring, 999);
  assert(!ring.begin());
  ring.set_muted(false);
  add_sample(ring, -123);
  assert(ring.begin());
  assert(read_sample(ring) == -123);
  assert(!ring.take(out, sizeof(out)));

  // In-session overflow rejects the new frame; it never overwrites the command's first word.
  for (size_t i = 0; i < memory.size() / 2; ++i) add_sample(ring, i);
  add_sample(ring, -1, false);
  assert(read_sample(ring) == 0);
  ring.set_muted(true);
  assert(!ring.take(out, sizeof(out)));
  for (uint8_t byte : memory) assert(byte == 0);
}
