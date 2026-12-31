# factory-fleet-sim

Simulated robots deliver parts to simulated PLC stations over Modbus TCP. The
orders and results live in a SQL database that acts as a small mock MES.
Everything here is simulated. There are no real robots or PLCs.

**Status:** steps 1 to 5 of 6 are done.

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
| WAIT_TURN | the station's key | 43 s with 3 robots |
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

## When the connection drops

- The robot reconnects while UNDOCKING and clears "docked".
- The station remembers its last completed order. If the robot never
  saw the results, it uses this memory to turn `unknown` into `yes` or
  `no`. If the station restarted, it has forgotten, so the answer stays
  `unknown`.
- A docked robot sends a heartbeat every 0.2 s. If it stops for 2 s, the
  station stops the transfer and stays blocked until an operator resets
  it. A real robot could still be standing at the dock.
- A simulated transfer happens completely or not at all. A real station
  could stop with only some of the parts moved.

## Retries and held orders

| Delivered | What happens to the order |
|---|---|
| `yes` | COMPLETE, even if undocking had a problem afterwards |
| `no` | Tried again, at most 3 attempts, then FAILED |
| `unknown` | HELD until an operator checks. It is never retried. |

A chaos test cuts connections and restarts stations at random moments. It
checks that no simulated order is ever delivered twice.

## When the program crashes

The station's memory is saved in the database before docking. When the fleet
starts again, it settles every unfinished order first:

- Never docked: the order goes back in the queue.
- Was docked: it asks the station, then the order is COMPLETE, tried again or
  HELD.

Only one fleet program can use a database at a time. The tests really kill the
program at random moments and check that no simulated order is delivered twice.

## When a robot stops or a station breaks

- A stopped robot cannot explain what happened, so the fleet manager asks the
  station. If the parts did not arrive, another robot takes the order.
- A station that fails 3 times in a row is paused for 10 s (a circuit breaker).
  Then it is checked without an order, and only one order is risked at first.
- After 3 failed checks, the station is given up. Its orders wait as NEW for the
  next run.

## The C++ driver

The handoff can be done by a separate C++17 program. It builds the Modbus TCP
messages itself, without a library. Python and C++ talk in lines of text:

    C++:    READY 77 3 9 5     may I dock? (the station's memory)
    Python: DOCK               sent only after `unknown` is saved
    C++:    STAGE DOCKED ...   where it is
    C++:    END                it has undocked

- Without DOCK, the driver leaves without docking.
- If the driver crashes or hangs, Python makes sure it is gone and asks the
  station what happened.
- If the Python program is killed, the driver undocks by itself.
- Most fault tests run with both drivers.

Build and test it (needs CMake, a C++17 compiler and GoogleTest):

    cmake -S cpp -B cpp/build -DSANITIZE=ON
    cmake --build cpp/build
    ctest --test-dir cpp/build
    PYTHONPATH=src python -m fleet_sim --driver cpp

`SANITIZE` adds checks for memory errors. Leave it out for a faster program.

## Operator commands

    PYTHONPATH=src python -m fleet_sim.operator_cli held
    PYTHONPATH=src python -m fleet_sim.operator_cli delivered 103
    PYTHONPATH=src python -m fleet_sim.operator_cli not-delivered 106
    PYTHONPATH=src python -m fleet_sim.operator_cli reset-station B --port 5020

To get some held orders to practise on, run the demo with `--bad-station`.
Every operator action is saved in the database.

## Known limitations

- The station key only works while all the robots run in one program.
- A stopped robot, or a station that was given up, stays out until the fleet
  program is started again.
- Robots can wait at a busy station while another station is free. Step 6
  will measure this.
- The fleet program needs Linux or WSL2, because of the file lock it uses.
- An order that goes back in the queue after the robots have finished waits
  until the fleet runs again.

## Run it

Needs Linux or WSL2 and Python 3.11 or newer.

    python3 -m venv .venv
    source .venv/bin/activate
    pip install -r requirements.txt
    PYTHONPATH=src python -m fleet_sim --robots 3

One demo order goes to a station that does not exist, on purpose. The results
are saved in `demo.db`, which is made new on every run.

## Run it with Docker

This starts two stations, a fleet that waits for orders, and the dashboard on
http://localhost:8080:

    docker compose up --build --detach
    docker compose exec fleet python -m fleet_sim.operator_cli \
        --db /data/fleet.db add-order 1 5 A
    docker compose logs fleet
    docker compose down

- `down` takes no new orders. Every robot finishes and undocks first.
- The database is in a named volume, so the orders are still there after a
  restart. `docker compose down --volumes` deletes them.
- The stations cannot be reached from outside Docker.
- There is only one fleet container, because the station keys only work inside
  one program.

`docker/smoke_test.sh` starts everything, stops it while the robots work, and
checks that no order is cut off or lost.

## Dashboard

A web page that shows the orders, the held orders and recent problems. To see
the results of the demo without Docker:

    PYTHONPATH=src python -m fleet_sim.dashboard --db demo.db

It is read-only: it opens the database read-only and has no buttons. Operator
actions stay in the terminal. It has no login, so it only listens on this
computer.

## Test it

    python -m pytest

GitHub runs all the Python, C++ and Docker tests on every push.

If ROS 2 is loaded in your terminal, run `unset PYTHONPATH` first.

## Plan

- [x] 1. One robot, one station, one order
- [x] 2. Safe handoff with a timeout for each stage
- [x] 3. Several robots, an order queue and a SQL mock MES
- [x] 4. Faults and recovery
- [x] 5. C++17 station driver, web dashboard, Docker and CI
- [ ] 6. Benchmark with measured, simulated results
