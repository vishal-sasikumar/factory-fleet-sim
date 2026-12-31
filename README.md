# factory-fleet-sim

Simulated robots deliver parts to simulated PLC stations over Modbus TCP. The
orders and results live in a SQL database that acts as a small mock MES.
Everything here is simulated. There are no real robots or PLCs.

**Status:** steps 1 to 3 of 6 are done.

## How it works

    SQLite (mock MES) <-> Fleet manager -> 1 to 5 robots <- Modbus TCP -> Stations

1. Orders wait in the database as NEW.
2. A free robot takes the oldest order. Finding and assigning it is one
   transaction, so two robots can never take the same order.
3. The robot drives to the station and waits for its turn. Each station has
   one key, handed out first come, first served.
4. The robot does the handoff. The result and the stage times are saved.

Each delivery goes through these stages:

    DRIVING -> WAIT_TURN -> WAIT_READY -> DOCKED -> TRANSFER -> UNDOCKING -> FINISHED

| Stage | The robot waits for | Limit |
|---|---|---|
| WAIT_TURN | the station's key | 35.8 s with 3 robots |
| WAIT_READY | "ready" on and "done" off | 5 s |
| DOCKED | "ready" off, so the station has started | 1 s |
| TRANSFER | "done" on, then it checks the count and order ID | 5 s |
| UNDOCKING | "done" off and "ready" on | 1 s |

The limits are chosen settings, not measurements. The WAIT_TURN limit is
calculated from the others and grows with the number of robots.

## When something fails

- The failure reason names the stage where it happened. The first reason is
  kept.
- After docking has been attempted, the robot always goes through UNDOCKING
  before FAILED. Only then does it give the station's key back.
- "Docked" is sent only once. Clearing it is safe to repeat, so the robot
  resends that until it works or the stage limit is reached.
- Each order records if the parts were delivered: `yes`, `no` or `unknown`.
  `unknown` is saved in the database just before "docked" is sent. If that
  save fails, the robot does not dock.

## Known limitations

- The station key only works while all the robots run in one program.
- If a station breaks, its orders fail one after another. Step 4 will fix
  this.
- Robots can wait at a busy station while another station is free. Step 6
  will measure this.
- If the connection drops while a robot is docked, "docked" stays on and the
  station stays blocked. Step 4 will fix this.
- Failed orders are not retried, and orders that were running when the
  program stopped are not recovered. Step 4 will add this.

## Run it

Needs Linux or WSL2 and Python 3.11 or newer.

    python3 -m venv .venv
    source .venv/bin/activate
    pip install -r requirements.txt
    PYTHONPATH=src python -m fleet_sim --robots 3

One demo order goes to a station that does not exist, on purpose. The results
are saved in `demo.db`, which is made new on every run.

## Test it

    python -m pytest

If ROS 2 is loaded in your terminal, run `unset PYTHONPATH` first.

## Plan

- [x] 1. One robot, one station, one order
- [x] 2. Safe handoff with a timeout for each stage
- [x] 3. Several robots, an order queue and a SQL mock MES
- [ ] 4. Faults and recovery
- [ ] 5. C++17 station driver, web dashboard, Docker and CI
- [ ] 6. Benchmark with measured, simulated results
