# factory-fleet-sim

A simulated robot delivers parts to a simulated PLC station over Modbus TCP.
Everything here is simulated. There is no real robot or PLC.

**Status:** steps 1 and 2 of 6 are done: one robot, one station, one order at
a time, with a safe handoff.

## How it works

    Order -> Fleet manager -> Robot  <-- Modbus TCP -->  Station (simulated PLC)

Each delivery goes through these stages:

    DRIVING -> WAIT_READY -> DOCKED -> TRANSFER -> UNDOCKING -> FINISHED

| Stage | The robot waits for | Limit |
|---|---|---|
| WAIT_READY | "ready" on and "done" off | 5 s |
| DOCKED | "ready" off, so the station has started | 1 s |
| TRANSFER | "done" on, then it checks the count and order ID | 5 s |
| UNDOCKING | "done" off and "ready" on | 1 s |

The limits are chosen settings, not measurements. A stage can run over by up
to one Modbus request (0.3 s).

## When something fails

- The failure reason names the stage where it happened. The first reason is
  kept.
- After docking has been attempted, the robot always goes through UNDOCKING
  before FAILED.
- "Docked" is sent only once. Clearing it is safe to repeat, so the robot
  resends that until it works or the stage limit is reached.
- Each order records if the parts were delivered: `yes`, `no` or `unknown`.
  It becomes `unknown` just before "docked" is sent, because a lost reply does
  not mean the station missed the message.

## Known limitation

If the connection drops while the robot is docked, the robot cannot clear
"docked". The station then stays blocked. Step 4 will fix this.

## Run it

Needs Linux or WSL2 and Python 3.11 or newer.

    python3 -m venv .venv
    source .venv/bin/activate
    pip install -r requirements.txt
    PYTHONPATH=src python -m fleet_sim

The demo runs one good order and one with a wrong count, on purpose.

## Test it

    python -m pytest

If ROS 2 is loaded in your terminal, run `unset PYTHONPATH` first.

## Plan

- [x] 1. One robot, one station, one order
- [x] 2. Safe handoff with a timeout for each stage
- [ ] 3. Several robots, an order queue and a SQL mock MES
- [ ] 4. Faults and recovery
- [ ] 5. C++17 station driver, web dashboard, Docker and CI
- [ ] 6. Benchmark with measured, simulated results
