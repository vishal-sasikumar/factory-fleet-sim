# factory-fleet-sim

Simulated robots deliver parts to simulated PLC stations over Modbus TCP. The
orders and results live in a SQL database that acts as a small mock MES.
Everything here is simulated. There are no real robots or PLCs.

**Status:** all 6 steps are done.

![Three simulated robots deliver 12 orders to two stations, while one driver is
killed on purpose](docs/demo.gif)

*A simulated run at real speed, drawn from recorded times. The driver of one
robot is killed while it delivers order 4. The fleet asks the station, learns that
the parts arrived, and does not send them again.*

![The dashboard with completed, held and failed orders](docs/dashboard.png)

*The dashboard after the demo with `--bad-station`: one station counts wrong on
purpose.*

## Results (simulated)

- **More robots help, but less each time:** 58 orders per minute with 1 robot,
  152 with 3 and 192 with 5. With 5 robots, they spend 32% of their time
  waiting, because there are only 2 stations.
- **The prediction was close:** the measured speed was always lower than
  predicted, by about 3% to 6%.
- **C++ was not faster than Python here.** Most of the time is simulated driving
  and transfer, which no language can speed up.
- **0 of 9000 orders were delivered twice,** also with cut connections and
  killed programs. This is what was measured, not a proof that it can never
  happen.
- **13 of 9000 orders failed,** all of them in the runs with faults. An order is
  given up after 3 attempts. None of the 13 had arrived.
- **A crashed driver costs the most speed** of the single faults, at the rates
  chosen here: 96 orders per minute, instead of 152. A robot that is lost at the dock blocks the station until the
  operator comes.
- **With all faults together,** 589 of 600 orders were completed. In a typical
  run, the slowest 5% took more than 46 s, because a retry goes to the back of
  the queue.

<!-- results start -->
**Everything here is simulated.** There are no real robots or PLCs.

- **Computer:** Intel(R) Core(TM) Ultra 9 275HX, 24 cores, Linux-6.6.87.2-microsoft-standard-WSL2-x86_64-with-glibc2.39, Python 3.12.3. Run directly in WSL2, not in Docker.
- **Commit:** `8e87d66`, from 2026-12-31T09:44:06+00:00 to 2026-12-31T11:26:34+00:00
- **Chosen, not measured:** 0.5 s driving, 0.5 s transfer, 2 stations
- **Orders:** 120 per run, half for each station, in a shuffled order (seeds 101, 102, 103, 104, 105). In a perfect A, B, A, B order, robots would wait less.
- **Repeats:** 5 for every setup, run in mixed order. Numbers are the median (lowest–highest).
- **Runs:** 75 valid, 8 invalid. All of them are in `results/`.

### A. More robots

| Robots | Driver | Best possible | Predicted | Measured orders/min | Cycle time, median (s) | Cycle time, 95% (s) | Overhead (ms) | Waiting for a turn (%) |
|---|---|---|---|---|---|---|---|---|
| 1 | C++ | 60 | 60 | 58 (57–58) | 1.04 (1.04–1.04) | 1.05 (1.05–1.05) | 35 (35–35) | 0 (0–0) |
| 1 | Python | 60 | 60 | 58 (58–58) | 1.04 (1.04–1.04) | 1.05 (1.05–1.05) | 37 (36–37) | 0 (0–0) |
| 2 | C++ | 120 | 119 | 113 (113–113) | 1.05 (1.04–1.05) | 1.08 (1.08–1.08) | 36 (35–37) | 1 (1–2) |
| 2 | Python | 120 | 119 | 113 (113–113) | 1.04 (1.04–1.05) | 1.08 (1.08–1.08) | 37 (36–38) | 1 (1–2) |
| 3 | C++ | 180 | 158 | 152 (142–153) | 1.07 (1.05–1.07) | 1.61 (1.61–1.62) | 34 (34–37) | 12 (11–18) |
| 3 | Python | 180 | 158 | 152 (142–154) | 1.06 (1.06–1.08) | 1.61 (1.60–1.62) | 38 (37–38) | 12 (11–17) |
| 4 | C++ | 236 | 186 | 179 (164–181) | 1.09 (1.08–1.55) | 2.13 (1.66–2.15) | 35 (34–36) | 21 (20–28) |
| 4 | Python | 236 | 186 | 178 (162–181) | 1.10 (1.09–1.55) | 2.13 (1.68–2.17) | 38 (35–41) | 21 (20–28) |
| 5 | C++ | 236 | 205 | 192 (183–199) | 1.59 (1.58–1.59) | 2.15 (2.14–2.69) | 36 (35–36) | 32 (30–36) |
| 5 | Python | 236 | 205 | 192 (182–198) | 1.58 (1.58–1.59) | 2.16 (2.16–2.70) | 39 (38–40) | 32 (30–36) |

- **Best possible:** nobody ever waits. **Predicted:** robots wait in line, but
  the software needs no time. Both were calculated and committed before measuring,
  for 120 orders.
- **Cycle time, 95%:** 95% of the orders were finished within this time.
- **Overhead:** the median cycle time of an order minus its *measured* driving,
  waiting and transfer times. It includes polling: the robot and the station each
  look every 10 ms and 10 ms. (A free robot looks for work every 50 ms.)

### B. Faults

3 robots with the C++ driver. The faults come at random moments, on average:

- `connection_cut`: every 5 s
- `station_restart`: every 10 s
- `driver_crash`: every 10 s
- `fleet_crash`: every 20 s

The seed of a run also sets its fault moments. One simulated operator does one job
at a time and needs 5 s for each. That time is an assumption.
"Without operator" leaves out the time when an order was on hold, or its station was
blocked, until the operator was done. It still includes waiting in line again.

| Fault | Faults per run | Orders completed | Orders/min | Cycle time, median (s) | 95% (s) | 95% without operator (s) | Operator actions per 100 orders |
|---|---|---|---|---|---|---|---|
| `connection_cut` | 11 (6–12) | 600 of 600 | 145 (139–150) | 1.07 (1.06–1.07) | 1.61 (1.61–16.13) | 1.61 (1.61–16.13) | 0.0 |
| `driver_crash` | 4 (2–9) | 598 of 600 | 96 (70–114) | 1.59 (1.07–1.61) | 23.93 (4.52–58.92) | 18.74 (4.28–45.57) | 3.0 |
| `fleet_crash` | 4 (0–7) | 600 of 600 | 143 (131–153) | 1.07 (1.06–1.09) | 14.60 (1.60–35.33) | 14.60 (1.60–35.33) | 0.0 |
| `station_restart` | 5 (4–13) | 600 of 600 | 141 (116–150) | 1.06 (1.06–1.07) | 1.61 (1.61–15.59) | 1.61 (1.61–2.33) | 3.2 |
| all four | 39 (24–54) | 589 of 600 | 77 (67–108) | 1.61 (1.10–1.61) | 46.59 (40.77–69.87) | 36.96 (30.60–49.58) | 7.5 |

### Deliveries, checked against the stations' own logs

- **0 of 9000** orders were delivered twice.
- **0 of 9000** orders were marked COMPLETE without arriving.
- **0 of 9000** orders arrived but were marked FAILED.
- 13 orders ended as FAILED, 0 were not finished in time, and the fleet program
  ended by itself 0 times.
<!-- results end -->

### How it was measured

- The predictions, the settings and the code were committed before the full
  benchmark. This is the first full run.
- **Invalid runs:** 8 (in 8, the computer's clock jumped or stood still for more
  than 2 s). Each was repeated with the same seed and is still in the raw data.
- **Why the order matters:** each station gets 60 orders, but shuffled. In a
  perfect A, B, A, B order, the same calculation gives 236 orders per minute
  with 4 robots, not 186.
- **The faults are far more frequent than in a real factory.** They were chosen
  to put stress on the recovery.
- Everything ran on one laptop. Real robots, networks and PLCs would give other
  numbers.

Run it yourself (the full benchmark took about 1 hour 45 minutes):

    PYTHONPATH=src python -m benchmark.predict
    PYTHONPATH=src python -m benchmark.run --trial
    PYTHONPATH=src python -m benchmark.report --trial

Without `--trial`, it runs the full benchmark. It goes on where it stopped, so
move `results/full` away first to measure everything again.

## How it works

![Architecture: the fleet program works between a SQLite database and two simulated
PLC stations. The dashboard only reads the database, and an operator can reset a
station](docs/architecture.svg)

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
- Robots can wait at a busy station while another station is free. The
  results above show how much time this costs.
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

## Make the moving picture

    pip install -r demo/requirements.txt
    PYTHONPATH=src python -m demo.record
    PYTHONPATH=src python -m demo.draw

The first program runs the real fleet and saves every time in
`demo/recording.json`. The second one only draws it. The simulation has no map,
so the positions on the floor are drawn, not measured. The driving and transfer
times are longer than in the benchmark, so that people can follow.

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
- [x] 6. Benchmark with measured, simulated results
