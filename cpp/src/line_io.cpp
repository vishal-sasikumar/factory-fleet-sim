#include "line_io.hpp"

#include <poll.h>
#include <unistd.h>

#include <array>
#include <cerrno>

void LineIo::say(const std::string& line) {
  const std::string text = line + "\n";
  std::size_t sent = 0;
  while (sent < text.size()) {
    const ssize_t count =
        ::write(output_, text.data() + sent, text.size() - sent);
    if (count > 0) {
      sent += static_cast<std::size_t>(count);
    } else if (errno != EINTR) {
      return;
    }
  }
}

std::optional<std::string> LineIo::hear(std::chrono::milliseconds limit) {
  using Clock = std::chrono::steady_clock;
  const auto deadline = Clock::now() + limit;
  while (true) {
    const std::size_t end = waiting_.find('\n');
    if (end != std::string::npos) {
      const std::string line = waiting_.substr(0, end);
      waiting_.erase(0, end + 1);
      return line;
    }
    const auto left = std::chrono::ceil<std::chrono::milliseconds>(
        deadline - Clock::now());
    if (closed_ || left.count() <= 0 || !read_more(left)) {
      return std::nullopt;
    }
  }
}

bool LineIo::input_closed() {
  read_more(std::chrono::milliseconds(0));
  return closed_;
}

bool LineIo::read_more(std::chrono::milliseconds limit) {
  if (closed_) {
    return false;
  }
  pollfd item{input_, POLLIN, 0};
  const int ready = ::poll(&item, 1, static_cast<int>(limit.count()));
  if (ready < 0 && errno == EINTR) {
    return true;  // try again
  }
  if (ready <= 0) {
    return false;
  }
  std::array<char, 256> buffer;
  const ssize_t count = ::read(input_, buffer.data(), buffer.size());
  if (count <= 0) {
    closed_ = count == 0 || errno != EINTR;
    return !closed_;
  }
  waiting_.append(buffer.data(), static_cast<std::size_t>(count));
  return true;
}
