// The conversation with the Python program: one line of text at a time.
#pragma once

#include <chrono>
#include <optional>
#include <string>

class LineIo {
 public:
  LineIo(int input, int output) : input_(input), output_(output) {}

  // Send one line at once, without keeping it in a buffer. If nobody is
  // listening any more, the line is lost, but we can still undock safely.
  void say(const std::string& line);

  // Wait for one line. Returns nothing if the time runs out or the input
  // is closed.
  std::optional<std::string> hear(std::chrono::milliseconds limit);

  // True if the Python program is gone.
  bool input_closed();

 private:
  // Read what is there. Returns false if the time runs out or it is closed.
  bool read_more(std::chrono::milliseconds limit);

  int input_;
  int output_;
  bool closed_ = false;
  std::string waiting_;  // text that is not a complete line yet
};
