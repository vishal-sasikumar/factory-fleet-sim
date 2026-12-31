# factory-fleet-sim

A simulated robot delivers parts to a simulated PLC station over Modbus TCP.
Everything here is simulated. There is no real robot or PLC.

**Status:** step 1 of 6 is done: one robot, one station, one order.

## How it works

    Order -> Fleet manager -> Robot  <-- Modbus TCP -->  Station (simulated PLC)

1. The robot waits for the station to be ready, with "done" off.
2. It writes the order ID and quantity, then sets "docked".
3. The station simulates the transfer, reports the parts count and order ID,
   then sets "done".
4. The robot checks both values and undocks. It also undocks after an error,
   as long as the connection still works.
5. The station resets, and the order ends as COMPLETE. If anything went
   wrong, it ends as FAILED with a reason.

## Run it

Needs Linux or WSL2 and Python 3.11 or newer.

    python3 -m venv .venv
    source .venv/bin/activate
    pip install -r requirements.txt
    PYTHONPATH=src python -m fleet_sim

## Test it

    python -m pytest

If ROS 2 is loaded in your terminal, run `unset PYTHONPATH` first.

## Plan

- [x] 1. One robot, one station, one order
- [ ] 2. Safe handoff with a timeout for each stage
- [ ] 3. Several robots, an order queue and a SQL mock MES
- [ ] 4. Faults and recovery
- [ ] 5. C++17 station driver, web dashboard, Docker and CI
- [ ] 6. Benchmark with measured, simulated results
