// Tests for the Modbus messages. No network is needed here.
#include "modbus.hpp"

#include <gtest/gtest.h>

#include <algorithm>
#include <string>

namespace {

using modbus::Bytes;
using modbus::ModbusError;
using modbus::ReplyReader;

// A complete reply to "read 3 discrete inputs" with transaction ID 0x1234.
const Bytes kReply{0x12, 0x34, 0x00, 0x00, 0x00, 0x04, 0x01, 0x02, 0x01, 0x05};

// Run some code and return the ModbusError message, or "" if there is none.
template <typename Code>
std::string error_of(Code code) {
  try {
    code();
  } catch (const ModbusError& error) {
    return error.what();
  }
  return "";
}

Bytes read_all(const Bytes& message, std::uint16_t transaction_id = 0x1234) {
  ReplyReader reader(transaction_id);
  std::size_t position = 0;
  while (reader.missing() > 0 && position < message.size()) {
    const std::size_t size =
        std::min(reader.missing(), message.size() - position);
    reader.add(message.data() + position, size);
    position += size;
  }
  return reader.body();
}

TEST(Requests, MatchTheModbusStandardByteForByte) {
  EXPECT_EQ(modbus::read_discrete_inputs(0x1234, 0, 3),
            (Bytes{0x12, 0x34, 0, 0, 0, 6, 1, 0x02, 0, 0, 0, 3}));
  EXPECT_EQ(modbus::read_input_registers(1, 2, 4),
            (Bytes{0, 1, 0, 0, 0, 6, 1, 0x04, 0, 2, 0, 4}));
  EXPECT_EQ(modbus::write_coil(1, 0, true),
            (Bytes{0, 1, 0, 0, 0, 6, 1, 0x05, 0, 0, 0xFF, 0}));
  EXPECT_EQ(modbus::write_coil(1, 0, false),
            (Bytes{0, 1, 0, 0, 0, 6, 1, 0x05, 0, 0, 0, 0}));
  EXPECT_EQ(modbus::write_register(1, 2, 0xABCD),
            (Bytes{0, 1, 0, 0, 0, 6, 1, 0x06, 0, 2, 0xAB, 0xCD}));
  EXPECT_EQ(modbus::write_registers(1, 0, {65535, 5}),
            (Bytes{0, 1, 0, 0, 0, 11, 1, 0x10, 0, 0, 0, 2, 4, 0xFF, 0xFF, 0, 5}));
}

TEST(Requests, RegisterCountIsLimited) {
  EXPECT_THROW(modbus::write_registers(1, 0, {}), std::invalid_argument);
  EXPECT_NO_THROW(
      modbus::write_registers(1, 0, std::vector<std::uint16_t>(123)));
  EXPECT_THROW(modbus::write_registers(1, 0, std::vector<std::uint16_t>(124)),
               std::invalid_argument);
}

TEST(ReplyReader, ReadsAWholeReply) {
  EXPECT_EQ(read_all(kReply), (Bytes{0x02, 0x01, 0x05}));
}

TEST(ReplyReader, ReadsAReplySplitIntoSingleBytes) {
  ReplyReader reader(0x1234);
  for (const std::uint8_t byte : kReply) {
    ASSERT_GT(reader.missing(), 0u);
    reader.add(&byte, 1);
  }
  EXPECT_EQ(reader.missing(), 0u);
  EXPECT_EQ(reader.body(), (Bytes{0x02, 0x01, 0x05}));
}

TEST(ReplyReader, NoticesAReplyCutOffAtAnyPoint) {
  for (std::size_t size = 0; size < kReply.size(); ++size) {
    const Bytes part(kReply.begin(), kReply.begin() + size);
    EXPECT_EQ(error_of([&] { read_all(part); }), "reply was cut off")
        << "after " << size << " bytes";
  }
}

TEST(ReplyReader, NeverAsksForBytesOfTheNextReply) {
  ReplyReader reader(0x1234);
  EXPECT_EQ(reader.missing(), 7u);
  reader.add(kReply.data(), 7);
  EXPECT_EQ(reader.missing(), 3u);
  EXPECT_THROW(reader.add(kReply.data(), 4), std::invalid_argument);
}

TEST(ReplyReader, RejectsWrongHeaders) {
  const auto error_with = [](std::size_t position, std::uint8_t value) {
    Bytes message = kReply;
    message[position] = value;
    return error_of([&] { read_all(message); });
  };
  EXPECT_EQ(error_with(0, 0x99), "reply has the wrong transaction ID");
  EXPECT_EQ(error_with(1, 0x99), "reply has the wrong transaction ID");
  EXPECT_EQ(error_with(3, 1), "reply is not Modbus");
  EXPECT_EQ(error_with(4, 0xFF), "reply has an impossible length");
  EXPECT_EQ(error_with(5, 2), "reply has an impossible length");
  EXPECT_EQ(error_with(5, 255), "reply has an impossible length");
  EXPECT_EQ(error_with(6, 2), "reply is from the wrong device");
}

TEST(Parse, Bits) {
  EXPECT_EQ(modbus::parse_bits({0x02, 1, 0b101}, 3),
            (std::vector<bool>{true, false, true}));
  EXPECT_EQ(modbus::parse_bits({0x02, 2, 0, 0b10}, 10),
            (std::vector<bool>{false, false, false, false, false, false, false,
                               false, false, true}));
}

TEST(Parse, Registers) {
  EXPECT_EQ(modbus::parse_registers({0x04, 4, 0xFF, 0xFF, 0x00, 0x05}, 2),
            (std::vector<std::uint16_t>{65535, 5}));
}

TEST(Parse, ErrorReplyFromTheStation) {
  EXPECT_EQ(error_of([] { modbus::parse_bits({0x82, 2}, 3); }),
            "station refused the request, error code 2");
  EXPECT_EQ(error_of([] { modbus::parse_registers({0x84}, 1); }),
            "station refused the request, error code missing");
  EXPECT_EQ(error_of([] {
              modbus::check_write_reply({0x85, 4},
                                        modbus::write_coil(1, 0, true));
            }),
            "station refused the request, error code 4");
}

TEST(Parse, RejectsWrongReplies) {
  EXPECT_EQ(error_of([] { modbus::parse_bits({}, 3); }), "empty reply");
  EXPECT_EQ(error_of([] { modbus::parse_bits({0x04, 1, 5}, 3); }),
            "reply has the wrong function code");
  // Too few data bytes, too many, and a byte count that lies.
  for (const Bytes& body : {Bytes{0x04, 4, 0, 1, 0}, Bytes{0x04, 2, 0, 1},
                            Bytes{0x04, 4, 0, 1, 0, 2, 0},
                            Bytes{0x04, 200, 0, 1, 0, 2}, Bytes{0x04}}) {
    EXPECT_EQ(error_of([&] { modbus::parse_registers(body, 2); }),
              "reply has the wrong size");
  }
}

TEST(Parse, WriteReplyMustMatchTheRequest) {
  const Bytes request = modbus::write_registers(1, 0, {7, 5});
  EXPECT_NO_THROW(modbus::check_write_reply({0x10, 0, 0, 0, 2}, request));
  for (const Bytes& body :
       {Bytes{0x10, 0, 1, 0, 2}, Bytes{0x10, 0, 0, 0, 1}, Bytes{0x10, 0, 0},
        Bytes{0x10, 0, 0, 0, 2, 0}}) {
    EXPECT_EQ(error_of([&] { modbus::check_write_reply(body, request); }),
              "write reply does not match the request");
  }
}

}  // namespace
