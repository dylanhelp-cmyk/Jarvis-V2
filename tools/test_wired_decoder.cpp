#include <algorithm>
#include <array>
#include <cassert>
#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>
#include "improv.h"

namespace api {
using psk_t = std::array<uint8_t, 32>;
struct Server {
  bool active = false;
  bool storage_failed = false;
  psk_t saved{}, live{};
  Server &get_noise_ctx() { return *this; }
  bool has_psk() const { return active; }
  bool save_noise_psk(const psk_t &key, bool make_active) {
    assert(!make_active);
    if (storage_failed)
      return false;
    saved = key;
    return true;
  }
  void set_noise_psk(const psk_t &key) {
    live = key;
    active = true;
  }
} server;
Server *global_api_server = &server;
}  // namespace api

struct Device {
  const char *get_name() const { return "test-node"; }
} App;
constexpr size_t MAC_ADDRESS_PRETTY_BUFFER_SIZE = 18;
const char *get_mac_address_pretty_into_buffer(char *) { return "00:11:22:33:44:55"; }

struct Serial {
  std::vector<uint8_t> rx_buffer_, answer;
  void send_response_(std::vector<uint8_t> &response) { answer = response; }
  bool accept(improv::ImprovCommand command) {
#include "usb_enrollment.inc"
    return false;
  }
  void send(uint8_t code, const std::vector<uint8_t> &fields, bool corrupt = false) {
    answer.clear();
    std::vector<uint8_t> frame = {'I', 'M', 'P', 'R', 'O', 'V', 1, 3,
                                  uint8_t(2 + fields.size()), code, uint8_t(fields.size())};
    frame.insert(frame.end(), fields.begin(), fields.end());
    uint8_t sum = 0;
    for (auto byte : frame)
      sum += byte;
    frame.push_back(corrupt ? sum + 1 : sum);
    frame.push_back('\n');
    for (uint8_t byte : frame) {
      auto position = rx_buffer_.size();
      rx_buffer_.push_back(byte);
      bool pending = improv::parse_improv_serial_byte(
          position, byte, rx_buffer_.data(),
          [this](improv::ImprovCommand cmd) { return accept(cmd); }, [](improv::Error) {});
      if (!pending)
        rx_buffer_.clear();
    }
  }
  bool status(uint8_t code, const std::string &expected) {
    return answer == improv::build_rpc_response(static_cast<improv::Command>(code),
        {"JRVS-WIRED-1", expected, "test-node", "00:11:22:33:44:55"}, false);
  }
};
int main() {
  Serial dev;
  dev.send(0xF1, {});
  assert(dev.status(0xF1, "ready"));
  std::vector<uint8_t> payload(33, 0);
  payload[0] = 32;
  dev.send(0xF2, payload);
  assert(dev.status(0xF2, "failed"));
  payload[1] = 0x61;
  dev.send(0xF2, payload, true);
  assert(dev.answer.empty() && !api::server.active);

  api::server.storage_failed = true;
  dev.send(0xF2, payload);
  assert(dev.status(0xF2, "failed") && !api::server.active);
  api::server.storage_failed = false;
  dev.send(0xF2, payload);
  assert(dev.status(0xF2, "stored") && api::server.active);
  assert(api::server.saved == api::server.live && api::server.live[0] == 0x61);

  payload[1] = 0x62;
  dev.send(0xF2, payload);
  assert(dev.status(0xF2, "locked") && api::server.live[0] == 0x61);
  dev.send(0xF1, {});
  assert(dev.status(0xF1, "locked"));
}
