// Tests for the TCP connection, against a fake station that misbehaves.
#include "connection.hpp"

#include <arpa/inet.h>
#include <gtest/gtest.h>
#include <sys/socket.h>
#include <unistd.h>

#include <functional>
#include <string>
#include <thread>

namespace {

using namespace std::chrono_literals;
using modbus::Bytes;

// Accepts one connection in its own thread and runs a script with it.
class FakeStation {
 public:
  explicit FakeStation(std::function<void(FakeStation&)> script) {
    listener_ = ::socket(AF_INET, SOCK_STREAM, 0);
    sockaddr_in address{};
    address.sin_family = AF_INET;
    address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    socklen_t size = sizeof(address);
    ::bind(listener_, reinterpret_cast<sockaddr*>(&address), size);
    ::listen(listener_, 1);
    ::getsockname(listener_, reinterpret_cast<sockaddr*>(&address), &size);
    port_ = ntohs(address.sin_port);
    thread_ = std::thread([this, script = std::move(script)] {
      client_ = ::accept(listener_, nullptr, nullptr);
      script(*this);
      hang_up();
    });
  }

  ~FakeStation() {
    ::shutdown(listener_, SHUT_RDWR);
    thread_.join();
    ::close(listener_);
  }

  std::uint16_t port() const { return port_; }

  // Read one request. All the requests in these tests have 12 bytes.
  Bytes receive() {
    Bytes request(12);
    ::recv(client_, request.data(), request.size(), MSG_WAITALL);
    return request;
  }

  void send(const Bytes& bytes) {
    ::send(client_, bytes.data(), bytes.size(), MSG_NOSIGNAL);
  }

  void hang_up() {
    if (client_ >= 0) {
      ::close(client_);
      client_ = -1;
    }
  }

  // Wait until the other side closes the connection.
  void wait_for_close() {
    char byte = 0;
    while (::recv(client_, &byte, 1, 0) > 0) {
    }
  }

 private:
  int listener_ = -1;
  int client_ = -1;
  std::uint16_t port_ = 0;
  std::thread thread_;
};

// A correct reply to "read 3 discrete inputs", saying 1, 0, 1.
Bytes good_reply(const Bytes& request) {
  return {request[0], request[1], 0, 0, 0, 4, 1, 0x02, 1, 0b101};
}

const std::vector<bool> kGoodBits{true, false, true};

std::string error_of(const std::function<void()>& code) {
  try {
    code();
  } catch (const std::runtime_error& error) {
    return error.what();
  }
  return "";
}

TEST(Connection, ReadsTwoRepliesInARow) {
  FakeStation station([](FakeStation& self) {
    const Bytes first = self.receive();
    self.send(good_reply(first));
    const Bytes second = self.receive();
    EXPECT_NE(first, second) << "the transaction ID must change";
    self.send(good_reply(second));
  });
  Connection connection("127.0.0.1", station.port(), 1s);
  EXPECT_EQ(connection.read_discrete_inputs(0, 3), kGoodBits);
  EXPECT_EQ(connection.read_discrete_inputs(0, 3), kGoodBits);
}

TEST(Connection, ReadsAReplyThatArrivesOneByteAtATime) {
  FakeStation station([](FakeStation& self) {
    for (const std::uint8_t byte : good_reply(self.receive())) {
      self.send({byte});
      std::this_thread::sleep_for(5ms);
    }
  });
  Connection connection("127.0.0.1", station.port(), 1s);
  EXPECT_EQ(connection.read_discrete_inputs(0, 3), kGoodBits);
}

TEST(Connection, SeparatesTwoRepliesThatArriveTogether) {
  FakeStation station([](FakeStation& self) {
    Bytes both = good_reply(self.receive());
    Bytes next = both;
    next[1] = static_cast<std::uint8_t>(next[1] + 1);
    both.insert(both.end(), next.begin(), next.end());
    self.send(both);
    self.receive();
  });
  Connection connection("127.0.0.1", station.port(), 1s);
  EXPECT_EQ(connection.read_discrete_inputs(0, 3), kGoodBits);
  EXPECT_EQ(connection.read_discrete_inputs(0, 3), kGoodBits);
}

TEST(Connection, NoticesAStationThatHangsUpInTheMiddle) {
  for (const std::size_t size : {0, 1, 6, 7, 9}) {
    FakeStation station([size](FakeStation& self) {
      const Bytes reply = good_reply(self.receive());
      self.send(Bytes(reply.begin(), reply.begin() + size));
    });
    Connection connection("127.0.0.1", station.port(), 1s);
    EXPECT_EQ(error_of([&] { connection.read_discrete_inputs(0, 3); }),
              "station closed the connection")
        << "after " << size << " bytes";
    EXPECT_FALSE(connection.is_open());
  }
}

TEST(Connection, GivesUpIfTheStationIsSilent) {
  FakeStation station([](FakeStation& self) { self.wait_for_close(); });
  Connection connection("127.0.0.1", station.port(), 100ms);
  const auto start = std::chrono::steady_clock::now();
  EXPECT_EQ(error_of([&] { connection.read_discrete_inputs(0, 3); }),
            "time limit reached, no answer");
  const auto waited = std::chrono::steady_clock::now() - start;
  EXPECT_GE(waited, 100ms);
  EXPECT_LT(waited, 1s);
}

TEST(Connection, TheLimitIsForTheWholeReplyNotForEachByte) {
  FakeStation station([](FakeStation& self) {
    for (const std::uint8_t byte : good_reply(self.receive())) {
      self.send({byte});
      std::this_thread::sleep_for(50ms);  // 500 ms in total
    }
  });
  Connection connection("127.0.0.1", station.port(), 200ms);
  EXPECT_EQ(error_of([&] { connection.read_discrete_inputs(0, 3); }),
            "time limit reached, no answer");
}

TEST(Connection, IsClosedAfterAWrongReply) {
  FakeStation station([](FakeStation& self) {
    Bytes reply = good_reply(self.receive());
    reply[1] = static_cast<std::uint8_t>(reply[1] + 1);
    self.send(reply);
    self.wait_for_close();
  });
  Connection connection("127.0.0.1", station.port(), 1s);
  EXPECT_EQ(error_of([&] { connection.read_discrete_inputs(0, 3); }),
            "reply has the wrong transaction ID");
  EXPECT_FALSE(connection.is_open());
  EXPECT_EQ(error_of([&] { connection.read_discrete_inputs(0, 3); }),
            "not connected");
}

TEST(Connection, ReportsAnErrorReply) {
  FakeStation station([](FakeStation& self) {
    const Bytes request = self.receive();
    self.send({request[0], request[1], 0, 0, 0, 3, 1, 0x85, 2});
    self.wait_for_close();
  });
  Connection connection("127.0.0.1", station.port(), 1s);
  EXPECT_EQ(error_of([&] { connection.write_coil(0, true); }),
            "station refused the request, error code 2");
}

TEST(Connection, FailsIfNothingIsListening) {
  std::uint16_t port = 0;
  {
    FakeStation station([](FakeStation&) {});
    port = station.port();
    Connection use_it_up("127.0.0.1", port, 1s);
  }
  EXPECT_EQ(error_of([&] { Connection("127.0.0.1", port, 1s); }),
            "could not connect to station: Connection refused");
}

}  // namespace
