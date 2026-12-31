#include "modbus.hpp"

#include <algorithm>

namespace modbus {
namespace {

// Modbus sends the high byte of a 16-bit number first.
void append_u16(Bytes& bytes, std::uint16_t value) {
  bytes.push_back(static_cast<std::uint8_t>(value >> 8));
  bytes.push_back(static_cast<std::uint8_t>(value & 0xFF));
}

std::uint16_t read_u16(const Bytes& bytes, std::size_t position) {
  return static_cast<std::uint16_t>((bytes.at(position) << 8) |
                                    bytes.at(position + 1));
}

// Header: transaction ID, protocol (always 0), length, device ID.
Bytes add_header(std::uint16_t transaction_id, const Bytes& body) {
  Bytes message;
  append_u16(message, transaction_id);
  append_u16(message, 0);
  append_u16(message, static_cast<std::uint16_t>(body.size() + 1));
  message.push_back(kDeviceId);
  message.insert(message.end(), body.begin(), body.end());
  return message;
}

Bytes simple_request(std::uint16_t transaction_id, std::uint8_t function,
                     std::uint16_t address, std::uint16_t value) {
  Bytes body{function};
  append_u16(body, address);
  append_u16(body, value);
  return add_header(transaction_id, body);
}

// An error reply has the function code plus 0x80, then an error number.
void check_function(const Bytes& body, std::uint8_t function) {
  if (body.empty()) {
    throw ModbusError("empty reply");
  }
  if (body[0] == (function | 0x80)) {
    const std::string code =
        body.size() > 1 ? std::to_string(body[1]) : "missing";
    throw ModbusError("station refused the request, error code " + code);
  }
  if (body[0] != function) {
    throw ModbusError("reply has the wrong function code");
  }
}

// A read reply: function code, number of data bytes, then the data.
void check_read_reply(const Bytes& body, std::uint8_t function,
                      std::size_t data_size) {
  check_function(body, function);
  if (body.size() != data_size + 2 || body[1] != data_size) {
    throw ModbusError("reply has the wrong size");
  }
}

}  // namespace

Bytes read_discrete_inputs(std::uint16_t transaction_id, std::uint16_t address,
                           std::uint16_t count) {
  return simple_request(transaction_id, kReadDiscreteInputs, address, count);
}

Bytes read_input_registers(std::uint16_t transaction_id, std::uint16_t address,
                           std::uint16_t count) {
  return simple_request(transaction_id, kReadInputRegisters, address, count);
}

Bytes write_coil(std::uint16_t transaction_id, std::uint16_t address,
                 bool value) {
  // The standard uses 0xFF00 for on and 0x0000 for off.
  return simple_request(transaction_id, kWriteCoil, address,
                        value ? 0xFF00 : 0x0000);
}

Bytes write_register(std::uint16_t transaction_id, std::uint16_t address,
                     std::uint16_t value) {
  return simple_request(transaction_id, kWriteRegister, address, value);
}

Bytes write_registers(std::uint16_t transaction_id, std::uint16_t address,
                      const std::vector<std::uint16_t>& values) {
  if (values.empty() || values.size() > 123) {
    throw std::invalid_argument("can write 1 to 123 registers at a time");
  }
  Bytes body{kWriteRegisters};
  append_u16(body, address);
  append_u16(body, static_cast<std::uint16_t>(values.size()));
  body.push_back(static_cast<std::uint8_t>(values.size() * 2));
  for (const std::uint16_t value : values) {
    append_u16(body, value);
  }
  return add_header(transaction_id, body);
}

ReplyReader::ReplyReader(std::uint16_t transaction_id)
    : transaction_id_(transaction_id) {}

std::size_t ReplyReader::missing() const {
  return total_size_ - buffer_.size();
}

void ReplyReader::add(const std::uint8_t* data, std::size_t size) {
  if (size > missing()) {
    throw std::invalid_argument("more bytes than the reply needs");
  }
  buffer_.insert(buffer_.end(), data, data + size);
  if (buffer_.size() == kHeaderSize) {
    check_header();
  }
}

void ReplyReader::check_header() {
  if (read_u16(buffer_, 0) != transaction_id_) {
    throw ModbusError("reply has the wrong transaction ID");
  }
  if (read_u16(buffer_, 2) != 0) {
    throw ModbusError("reply is not Modbus");
  }
  // The length counts the device ID and the body. The standard allows a
  // body of at most 253 bytes. We need at least a function code and 1 byte.
  const std::size_t length = read_u16(buffer_, 4);
  if (length < 3 || length > 254) {
    throw ModbusError("reply has an impossible length");
  }
  if (buffer_[6] != kDeviceId) {
    throw ModbusError("reply is from the wrong device");
  }
  total_size_ = kHeaderSize + length - 1;
}

Bytes ReplyReader::body() const {
  if (missing() > 0) {
    throw ModbusError("reply was cut off");
  }
  return Bytes(buffer_.begin() + kHeaderSize, buffer_.end());
}

std::vector<bool> parse_bits(const Bytes& body, std::size_t count) {
  check_read_reply(body, kReadDiscreteInputs, (count + 7) / 8);
  std::vector<bool> bits;
  for (std::size_t i = 0; i < count; ++i) {
    // 8 bits fit in each byte. The first one is the lowest bit.
    bits.push_back(((body[2 + i / 8] >> (i % 8)) & 1) != 0);
  }
  return bits;
}

std::vector<std::uint16_t> parse_registers(const Bytes& body,
                                           std::size_t count) {
  check_read_reply(body, kReadInputRegisters, count * 2);
  std::vector<std::uint16_t> values;
  for (std::size_t i = 0; i < count; ++i) {
    values.push_back(read_u16(body, 2 + i * 2));
  }
  return values;
}

void check_write_reply(const Bytes& body, const Bytes& request) {
  check_function(body, request.at(kHeaderSize));
  if (body.size() != 5 ||
      !std::equal(body.begin(), body.end(), request.begin() + kHeaderSize)) {
    throw ModbusError("write reply does not match the request");
  }
}

}  // namespace modbus
