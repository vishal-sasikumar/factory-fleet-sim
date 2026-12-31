// Modbus TCP messages: building requests and reading replies.
// There is no network code here, so everything can be tested directly.
#pragma once

#include <cstddef>
#include <cstdint>
#include <stdexcept>
#include <string>
#include <vector>

namespace modbus {

using Bytes = std::vector<std::uint8_t>;

// The reply was wrong, cut off, or an error message from the station.
class ModbusError : public std::runtime_error {
 public:
  using std::runtime_error::runtime_error;
};

constexpr std::uint8_t kDeviceId = 1;
constexpr std::size_t kHeaderSize = 7;

// Function codes from the Modbus standard.
constexpr std::uint8_t kReadDiscreteInputs = 0x02;
constexpr std::uint8_t kReadInputRegisters = 0x04;
constexpr std::uint8_t kWriteCoil = 0x05;
constexpr std::uint8_t kWriteRegister = 0x06;
constexpr std::uint8_t kWriteRegisters = 0x10;

// Requests. Each returns a complete message, ready to send.
// The transaction ID is a number we choose. The reply must repeat it.
Bytes read_discrete_inputs(std::uint16_t transaction_id, std::uint16_t address,
                           std::uint16_t count);
Bytes read_input_registers(std::uint16_t transaction_id, std::uint16_t address,
                           std::uint16_t count);
Bytes write_coil(std::uint16_t transaction_id, std::uint16_t address,
                 bool value);
Bytes write_register(std::uint16_t transaction_id, std::uint16_t address,
                     std::uint16_t value);
Bytes write_registers(std::uint16_t transaction_id, std::uint16_t address,
                      const std::vector<std::uint16_t>& values);

// Collects one reply. TCP may deliver it in several pieces, so call add()
// until missing() is 0.
class ReplyReader {
 public:
  explicit ReplyReader(std::uint16_t transaction_id);

  // How many more bytes are needed. Never read more than this.
  std::size_t missing() const;
  void add(const std::uint8_t* data, std::size_t size);

  // The reply without its header. Throws if it is not complete.
  Bytes body() const;

 private:
  void check_header();

  std::uint16_t transaction_id_;
  std::size_t total_size_ = kHeaderSize;  // grows once the header is read
  Bytes buffer_;
};

// These check a reply body and return its values.
std::vector<bool> parse_bits(const Bytes& body, std::size_t count);
std::vector<std::uint16_t> parse_registers(const Bytes& body,
                                           std::size_t count);
// A write reply repeats the function code, address, and value or count.
void check_write_reply(const Bytes& body, const Bytes& request);

}  // namespace modbus
