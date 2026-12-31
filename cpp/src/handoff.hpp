// One complete handoff at a station, with the same rules as the Python robot.
#pragma once

#include <chrono>
#include <cstdint>
#include <memory>
#include <string>

#include "connection.hpp"
#include "line_io.hpp"

struct Settings {
  using Milliseconds = std::chrono::milliseconds;

  std::string host;
  std::uint16_t port = 0;
  std::uint16_t order_id = 0;
  std::uint16_t quantity = 0;
  Milliseconds wait_ready{5000};
  Milliseconds docked{1000};
  Milliseconds transfer{5000};
  Milliseconds undocking{1000};
  Milliseconds request{300};
  Milliseconds dock_answer{5000};  // how long to wait for "DOCK"
};

// The driver says:
//   STAGE name               a new stage has started
//   READY a b c d            may I dock? (the station's memory)
//   RESULTS order quantity   what the station reported
//   FAILURE text             what went wrong in this stage
//   MEMORY a b c d           the station's memory after undocking
//   END                      the handoff is over
// It docks only after it hears DOCK.
class Handoff {
 public:
  Handoff(const Settings& settings, LineIo& io);

  // Returns false if it stopped because DOCK never came.
  bool run();

 private:
  using Clock = std::chrono::steady_clock;

  bool prepare();
  void dock();
  void transfer();
  void undock();

  void start_stage(const std::string& name, Settings::Milliseconds limit);
  void connect();
  std::string read_memory();
  // Wait for "ready" and "done". -1 means it does not matter.
  void wait_for(int ready, int done, bool heartbeat);
  void send_heartbeat();

  const Settings& settings_;
  LineIo& io_;
  std::unique_ptr<Connection> connection_;
  Clock::time_point deadline_;
  Clock::time_point last_beat_;
  std::uint16_t beat_;
};
