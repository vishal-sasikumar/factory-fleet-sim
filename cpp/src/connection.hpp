// One TCP connection to a station. Every request has a time limit.
#pragma once

#include <chrono>
#include <cstdint>
#include <stdexcept>
#include <string>
#include <vector>

#include "modbus.hpp"

class ConnectionError : public std::runtime_error {
 public:
  using std::runtime_error::runtime_error;
};

// The destructor closes the socket, so it can never be left open. This idea
// is called RAII. After any error the connection is closed too, because a
// late reply could otherwise be mistaken for the next one.
class Connection {
 public:
  using Milliseconds = std::chrono::milliseconds;

  // The limit is for connecting, and for each complete request.
  Connection(const std::string& host, std::uint16_t port, Milliseconds limit);
  ~Connection();
  Connection(const Connection&) = delete;
  Connection& operator=(const Connection&) = delete;

  bool is_open() const { return socket_ >= 0; }

  std::vector<bool> read_discrete_inputs(std::uint16_t address,
                                         std::uint16_t count);
  std::vector<std::uint16_t> read_input_registers(std::uint16_t address,
                                                  std::uint16_t count);
  void write_coil(std::uint16_t address, bool value);
  void write_register(std::uint16_t address, std::uint16_t value);
  void write_registers(std::uint16_t address,
                       const std::vector<std::uint16_t>& values);

 private:
  using Clock = std::chrono::steady_clock;  // never jumps

  // Send a request and check its reply. Closes the connection on any error.
  template <typename Parse>
  auto exchange(const modbus::Bytes& request, Parse parse);

  void send_all(const modbus::Bytes& message, Clock::time_point deadline);
  modbus::Bytes receive_reply(Clock::time_point deadline);
  void close();

  int socket_ = -1;
  Milliseconds limit_;
  std::uint16_t transaction_id_ = 0;
};
