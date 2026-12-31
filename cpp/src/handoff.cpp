#include "handoff.hpp"

#include <random>
#include <stdexcept>
#include <thread>

namespace {

using namespace std::chrono_literals;

// The Modbus addresses, the same as in registers.py.
constexpr std::uint16_t kCoilDocked = 0;
constexpr std::uint16_t kInputReady = 0;  // then "done", then "fault"
constexpr std::uint16_t kRegisterOrder = 0;  // then the quantity
constexpr std::uint16_t kRegisterHeartbeat = 2;
constexpr std::uint16_t kInputParts = 0;  // then the completed order ID
constexpr std::uint16_t kInputMemory = 2;  // 4 registers

constexpr auto kPollTime = 10ms;
constexpr auto kHeartbeatTime = 200ms;

class HandoffError : public std::runtime_error {
 public:
  using std::runtime_error::runtime_error;
};

std::uint16_t random_number() {
  std::random_device device;
  return static_cast<std::uint16_t>(device());
}

}  // namespace

Handoff::Handoff(const Settings& settings, LineIo& io)
    : settings_(settings), io_(io), beat_(random_number()) {}

bool Handoff::run() {
  bool docking_attempted = false;
  try {
    start_stage("WAIT_READY", settings_.wait_ready);
    if (!prepare()) {
      return false;
    }
    start_stage("DOCKED", settings_.docked);
    docking_attempted = true;
    dock();
    start_stage("TRANSFER", settings_.transfer);
    transfer();
  } catch (const std::runtime_error& error) {
    io_.say(std::string("FAILURE ") + error.what());
  }
  if (docking_attempted) {
    // Always undock, even after a failure.
    start_stage("UNDOCKING", settings_.undocking);
    try {
      undock();
    } catch (const std::runtime_error& error) {
      io_.say(std::string("FAILURE ") + error.what());
    }
  }
  io_.say("END");
  return true;
}

bool Handoff::prepare() {
  connect();
  wait_for(1, 0, false);
  const std::string memory = read_memory();
  io_.say("READY " + memory);
  if (io_.hear(settings_.dock_answer) != "DOCK") {
    return false;
  }
  // Time has passed, so look again. A station that restarted has a new
  // memory, and it would have forgotten the order too.
  const auto bits = connection_->read_discrete_inputs(kInputReady, 3);
  if (!bits[0] || bits[1] || read_memory() != memory) {
    throw HandoffError("station changed before docking");
  }
  // Write the order first. "Docked" is only set in the next stage.
  connection_->write_registers(kRegisterOrder,
                               {settings_.order_id, settings_.quantity});
  return !io_.input_closed();
}

void Handoff::dock() {
  // Send this only once. Never resend the start signal.
  connection_->write_coil(kCoilDocked, true);
  send_heartbeat();
  wait_for(0, -1, true);
}

void Handoff::transfer() {
  wait_for(-1, 1, true);
  const auto results = connection_->read_input_registers(kInputParts, 2);
  io_.say("RESULTS " + std::to_string(results[1]) + " " +
          std::to_string(results[0]));
}

void Handoff::undock() {
  // Clearing "docked" twice is safe, so resend until it works. If the
  // connection was lost, open a new one first.
  while (true) {
    try {
      if (!connection_->is_open()) {
        connect();
      }
      connection_->write_coil(kCoilDocked, false);
      break;
    } catch (const std::runtime_error& error) {
      if (Clock::now() >= deadline_) {
        throw HandoffError(std::string("could not clear docked: ") +
                           error.what());
      }
      std::this_thread::sleep_for(kPollTime);
    }
  }
  wait_for(1, 0, false);
  io_.say("MEMORY " + read_memory());
}

void Handoff::start_stage(const std::string& name,
                          Settings::Milliseconds limit) {
  io_.say("STAGE " + name);
  deadline_ = Clock::now() + limit;
}

void Handoff::connect() {
  connection_ = std::make_unique<Connection>(settings_.host, settings_.port,
                                             settings_.request);
}

std::string Handoff::read_memory() {
  std::string text;
  for (const auto value : connection_->read_input_registers(kInputMemory, 4)) {
    text += (text.empty() ? "" : " ") + std::to_string(value);
  }
  return text;
}

void Handoff::wait_for(int ready, int done, bool heartbeat) {
  while (true) {
    const auto bits = connection_->read_discrete_inputs(kInputReady, 3);
    if ((ready < 0 || bits[0] == (ready == 1)) &&
        (done < 0 || bits[1] == (done == 1))) {
      return;
    }
    if (bits[2]) {
      throw HandoffError("station is blocked and needs an operator");
    }
    if (Clock::now() >= deadline_) {
      std::string goal;
      if (ready >= 0) {
        goal += ready == 1 ? "ready on" : "ready off";
      }
      if (done >= 0) {
        goal += goal.empty() ? "" : " and ";
        goal += done == 1 ? "done on" : "done off";
      }
      throw HandoffError("time limit reached, waiting for " + goal);
    }
    if (heartbeat) {
      if (io_.input_closed()) {
        throw HandoffError("the fleet program is gone");
      }
      if (Clock::now() - last_beat_ >= kHeartbeatTime) {
        send_heartbeat();
      }
    }
    std::this_thread::sleep_for(kPollTime);
  }
}

void Handoff::send_heartbeat() {
  last_beat_ = Clock::now();
  connection_->write_register(kRegisterHeartbeat, ++beat_);
}
