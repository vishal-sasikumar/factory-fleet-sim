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
