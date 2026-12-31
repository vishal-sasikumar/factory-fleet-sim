// station_driver: one handoff at one station.
//
// Example: station_driver --host 127.0.0.1 --port 5020 --order 1 --quantity 5
// The time limits are in milliseconds, for example --transfer 5000.

#include <csignal>
#include <cstdio>
#include <exception>
#include <functional>
#include <iostream>
#include <map>
#include <stdexcept>
#include <string>

#include <unistd.h>

#include "handoff.hpp"

namespace {

long parse_number(const std::string& text, long low, long high) {
  std::size_t used = 0;
  long value = 0;
  try {
    value = std::stol(text, &used);
  } catch (const std::exception&) {
    used = 0;
  }
  if (used == 0 || used != text.size() || value < low || value > high) {
    throw std::invalid_argument("expected a number from " +
                                std::to_string(low) + " to " +
                                std::to_string(high) + ", got " + text);
  }
  return value;
}

Settings parse_arguments(int count, char** arguments) {
  Settings settings;
  const auto number = [](std::uint16_t& target) {
    return [&target](const std::string& text) {
      target = static_cast<std::uint16_t>(parse_number(text, 1, 65535));
    };
  };
  const auto limit = [](Settings::Milliseconds& target) {
    return [&target](const std::string& text) {
      target = Settings::Milliseconds(parse_number(text, 1, 600000));
    };
  };
  const std::map<std::string, std::function<void(const std::string&)>>
      options{
          {"--host", [&](const std::string& text) { settings.host = text; }},
          {"--port", number(settings.port)},
          {"--order", number(settings.order_id)},
          {"--quantity", number(settings.quantity)},
          {"--wait-ready", limit(settings.wait_ready)},
          {"--docked", limit(settings.docked)},
          {"--transfer", limit(settings.transfer)},
          {"--undocking", limit(settings.undocking)},
          {"--request", limit(settings.request)},
          {"--dock-answer", limit(settings.dock_answer)},
      };
  for (int i = 1; i < count; i += 2) {
    const auto option = options.find(arguments[i]);
    if (option == options.end() || i + 1 >= count) {
      throw std::invalid_argument(std::string("wrong option: ") +
                                  arguments[i]);
    }
    option->second(arguments[i + 1]);
  }
  if (settings.host.empty() || settings.port == 0 || settings.order_id == 0 ||
      settings.quantity == 0) {
    throw std::invalid_argument(
        "--host, --port, --order and --quantity are required");
  }
  return settings;
}

}  // namespace

int main(int count, char** arguments) {
  // If Python is gone, writing to it must not kill us while docked.
  std::signal(SIGPIPE, SIG_IGN);
  try {
    const Settings settings = parse_arguments(count, arguments);
    LineIo io(STDIN_FILENO, STDOUT_FILENO);
    if (!Handoff(settings, io).run()) {
      std::cerr << "no DOCK received, stopped without docking" << std::endl;
      return 3;
    }
    return 0;
  } catch (const std::exception& error) {
    std::cerr << "error: " << error.what() << std::endl;
    return 2;
  }
}
