#include "connection.hpp"

#include <fcntl.h>
#include <netdb.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <sys/socket.h>
#include <unistd.h>

#include <algorithm>
#include <array>
#include <cerrno>
#include <memory>
#include <system_error>

namespace {

using Clock = std::chrono::steady_clock;

std::string error_text(int error) {
  return std::generic_category().message(error);
}

// Wait until the socket can be read or written, or the deadline passes.
void wait_for(int socket, short events, Clock::time_point deadline) {
  while (true) {
    const auto left = std::chrono::ceil<std::chrono::milliseconds>(
        deadline - Clock::now());
    if (left.count() <= 0) {
      throw ConnectionError("time limit reached, no answer");
    }
    pollfd item{socket, events, 0};
    const int ready = ::poll(&item, 1, static_cast<int>(left.count()));
    if (ready > 0) {
      return;
    }
    if (ready < 0 && errno != EINTR) {
      throw ConnectionError("poll failed: " + error_text(errno));
    }
  }
}

// Returns a connected socket, or -1 and the reason.
int try_connect(const addrinfo& address, Clock::time_point deadline,
                std::string& reason) {
  // Non-blocking: connect, send and recv return at once, and we do the
  // waiting ourselves, with a deadline.
  const int fd = ::socket(address.ai_family,
                          address.ai_socktype | SOCK_NONBLOCK | SOCK_CLOEXEC,
                          address.ai_protocol);
  if (fd < 0) {
    reason = error_text(errno);
    return -1;
  }
  int error = 0;
  if (::connect(fd, address.ai_addr, address.ai_addrlen) < 0) {
    error = errno;
    if (error == EINPROGRESS) {
      try {
        wait_for(fd, POLLOUT, deadline);
        socklen_t size = sizeof(error);
        ::getsockopt(fd, SOL_SOCKET, SO_ERROR, &error, &size);
      } catch (const ConnectionError&) {
        error = ETIMEDOUT;
      }
    }
  }
  if (error != 0) {
    reason = error_text(error);
    ::close(fd);
    return -1;
  }
  // Send small messages right away instead of collecting them.
  const int on = 1;
  ::setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &on, sizeof(on));
  return fd;
}

}  // namespace

Connection::Connection(const std::string& host, std::uint16_t port,
                       Milliseconds limit)
    : limit_(limit) {
  const auto deadline = Clock::now() + limit;
  addrinfo hints{};
  hints.ai_family = AF_UNSPEC;
  hints.ai_socktype = SOCK_STREAM;
  addrinfo* found = nullptr;
  const int error = ::getaddrinfo(host.c_str(), std::to_string(port).c_str(),
                                  &hints, &found);
  if (error != 0) {
    throw ConnectionError("unknown host " + host + ": " +
                          ::gai_strerror(error));
  }
  const std::unique_ptr<addrinfo, decltype(&::freeaddrinfo)> addresses(
      found, &::freeaddrinfo);

  std::string reason;
  for (const addrinfo* item = found; item != nullptr; item = item->ai_next) {
    socket_ = try_connect(*item, deadline, reason);
    if (is_open()) {
      return;
    }
  }
  throw ConnectionError("could not connect to station: " + reason);
}

Connection::~Connection() { close(); }

void Connection::close() {
  if (is_open()) {
    ::close(socket_);
    socket_ = -1;
  }
}

template <typename Parse>
auto Connection::exchange(const modbus::Bytes& request, Parse parse) {
  if (!is_open()) {
    throw ConnectionError("not connected");
  }
  const auto deadline = Clock::now() + limit_;
  try {
    send_all(request, deadline);
    return parse(receive_reply(deadline));
  } catch (...) {
    close();
    throw;
  }
}

void Connection::send_all(const modbus::Bytes& message,
                          Clock::time_point deadline) {
  std::size_t sent = 0;
  while (sent < message.size()) {
    // MSG_NOSIGNAL: get an error, not a signal that kills the program.
    const ssize_t count = ::send(socket_, message.data() + sent,
                                 message.size() - sent, MSG_NOSIGNAL);
    if (count > 0) {
      sent += static_cast<std::size_t>(count);
    } else if (errno == EAGAIN || errno == EWOULDBLOCK) {
      wait_for(socket_, POLLOUT, deadline);
    } else if (errno != EINTR) {
      throw ConnectionError("could not send: " + error_text(errno));
    }
  }
}

modbus::Bytes Connection::receive_reply(Clock::time_point deadline) {
  modbus::ReplyReader reader(transaction_id_);
  std::array<std::uint8_t, 260> buffer;
  while (reader.missing() > 0) {
    wait_for(socket_, POLLIN, deadline);
    // Never ask for more than this reply still needs.
    const ssize_t count =
        ::recv(socket_, buffer.data(),
               std::min(buffer.size(), reader.missing()), 0);
    if (count > 0) {
      reader.add(buffer.data(), static_cast<std::size_t>(count));
    } else if (count == 0) {
      throw ConnectionError("station closed the connection");
    } else if (errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR) {
      throw ConnectionError("could not receive: " + error_text(errno));
    }
  }
  return reader.body();
}

std::vector<bool> Connection::read_discrete_inputs(std::uint16_t address,
                                                   std::uint16_t count) {
  return exchange(
      modbus::read_discrete_inputs(++transaction_id_, address, count),
      [&](const modbus::Bytes& body) {
        return modbus::parse_bits(body, count);
      });
}

std::vector<std::uint16_t> Connection::read_input_registers(
    std::uint16_t address, std::uint16_t count) {
  return exchange(
      modbus::read_input_registers(++transaction_id_, address, count),
      [&](const modbus::Bytes& body) {
        return modbus::parse_registers(body, count);
      });
}

void Connection::write_coil(std::uint16_t address, bool value) {
  const auto request = modbus::write_coil(++transaction_id_, address, value);
  exchange(request, [&](const modbus::Bytes& body) {
    modbus::check_write_reply(body, request);
  });
}

void Connection::write_register(std::uint16_t address, std::uint16_t value) {
  const auto request =
      modbus::write_register(++transaction_id_, address, value);
  exchange(request, [&](const modbus::Bytes& body) {
    modbus::check_write_reply(body, request);
  });
}

void Connection::write_registers(std::uint16_t address,
                                 const std::vector<std::uint16_t>& values) {
  const auto request =
      modbus::write_registers(++transaction_id_, address, values);
  exchange(request, [&](const modbus::Bytes& body) {
    modbus::check_write_reply(body, request);
  });
}
