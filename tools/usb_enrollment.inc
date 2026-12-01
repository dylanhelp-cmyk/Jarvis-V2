  // This is a private extension of the wired Improv transport. Its callback runs
  // after the upstream decoder validates the outer checksum and RPC body length.
  constexpr uint8_t query_code = 0xF1;
  constexpr uint8_t enroll_code = 0xF2;
  const auto code = static_cast<uint8_t>(command.command);
  if (code == query_code || code == enroll_code) {
    auto *server = api::global_api_server;
    auto &frame = this->rx_buffer_;
    const bool locked = server->get_noise_ctx().has_psk();
    const char *status = "invalid";
    if (code == query_code && frame.size() == 12) {
      status = locked ? "locked" : "ready";
    } else if (code == enroll_code && frame.size() == 45 && frame[11] == 32) {
      status = "locked";
      if (!locked) {
        api::psk_t key{};
        std::copy_n(frame.begin() + 12, key.size(), key.begin());
        const bool valid = std::any_of(key.begin(), key.end(), [](uint8_t b) { return b != 0; });
        status = "failed";
        // Persist and sync via ESPHome's own native preference first. No active
        // connection has been admitted, so activate immediately without a timer.
        if (valid && server->save_noise_psk(key, false)) {
          server->set_noise_psk(key);
          status = "stored";
        }
        volatile uint8_t *scratch = key.data();
        for (size_t i = 0; i < key.size(); i++) scratch[i] = 0;
      }
    }
    std::fill(frame.begin(), frame.end(), 0);
    char mac[MAC_ADDRESS_PRETTY_BUFFER_SIZE];
    auto reply = improv::build_rpc_response(command.command,
        {"JRVS-WIRED-1", status, App.get_name(), get_mac_address_pretty_into_buffer(mac)}, false);
    this->send_response_(reply);
    return false;
  }
