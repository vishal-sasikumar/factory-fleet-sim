"""Draws the recorded run as a moving picture.

  pip install -r demo/requirements.txt
  PYTHONPATH=src python -m demo.draw

The times all come from the recording. The simulation knows how long a drive
takes, but it has no map, so the positions on the floor are only drawn.
"""

import json
from pathlib import Path

from demo.record import RECORDING

PICTURE = Path(__file__).parent.parent / "docs" / "demo.gif"
WIDTH, HEIGHT = 900, 506
FRAME_TIME = 0.07  # seconds. GIF needs steps of 0.01 s.
LAST_FRAME = 3.0  # seconds, before it starts again

QUEUE_X, WAIT_X, DOCK_X, STATION_X = 210, 500, 660, 712
STATION_Y = {"A": 158, "B": 300}
HOME_Y = [162, 230, 298]

BACK, PANEL, LINE = "#171a19", "#1f2523", "#39413e"
TEXT, QUIET = "#e8ece9", "#9aa5a0"
GREEN, ORANGE, RED, BLUE = "#5cc98b", "#f2a950", "#f0776a", "#6fa8ff"


# ------------------------------------------------ what happens at one moment


def between(start: tuple, end: tuple, part: float) -> tuple[float, float]:
    part = min(max(part, 0.0), 1.0)
    part = part * part * (3 - 2 * part)  # starts and stops softly
    return tuple(a + (b - a) * part for a, b in zip(start, end))


def stage_at(trip: dict, now: float) -> str:
    current = trip["stages"][0][0]
    for stage, moment in trip["stages"]:
        if moment <= now:
            current = stage
    return current


def time_of(trip: dict, wanted: str) -> float | None:
    return next((time for stage, time in trip["stages"] if stage == wanted),
                None)


def settled_at(recording: dict, trip: dict) -> float:
    """When the database got the result of this trip."""
    return min(
        saved["time"]
        for saved in recording["saved"]
        if saved["order"] == trip["order"] and saved["time"] >= trip["end"]
    )


def waiting_place(recording: dict, trip: dict, now: float) -> tuple:
    """Robots that wait for the same station stand in one line."""
    arrived = time_of(trip, "WAIT_TURN")
    ahead = 0
    for other in recording["trips"]:
        came = time_of(other, "WAIT_TURN")
        left = time_of(other, "DOCKED") or other["end"]
        if (
            other["station"] == trip["station"]
            and came < arrived
            and left > now
        ):
            ahead += 1
    return WAIT_X - 62 * ahead, STATION_Y[trip["station"]]


def robot_at(recording: dict, robot: str, now: float) -> dict:
    """Where a robot is, what it carries and what it is doing."""
    home = (QUEUE_X, HOME_Y[recording["robots"].index(robot)])
    place, order, doing = home, None, "FREE"
    for trip in recording["trips"]:
        started = trip["stages"][0][1]
        if trip["robot"] != robot or started > now:
            continue
        arrived = time_of(trip, "WAIT_TURN")
        docked = time_of(trip, "DOCKED")
        if now < arrived:
            part = (now - started) / (arrived - started)
            goal = waiting_place(recording, trip, arrived)
            if place != home:  # first back to the queue, to get the parts
                if part < 0.5:
                    return {"place": between(place, home, part * 2),
                            "order": None, "doing": "DRIVING"}
                part = part * 2 - 1
            return {"place": between(home, goal, part),
                    "order": trip["order"], "doing": "DRIVING"}
        place = waiting_place(recording, trip, now)
        if docked is not None and now >= docked:
            dock = (DOCK_X, STATION_Y[trip["station"]])
            place = between(place, dock, (now - docked) / 0.25)
        order, doing = trip["order"], stage_at(trip, now)
        if now >= trip["end"]:
            order, doing = None, "FREE"
            if trip["lost"] and now < settled_at(recording, trip):
                order, doing = trip["order"], "CRASHED"
    return {"place": place, "order": order, "doing": doing}


def orders_at(recording: dict, now: float) -> dict:
    """The orders that wait, and how many are finished."""
    status = {entry["order"]: "NEW" for entry in recording["orders"]}
    for trip in recording["trips"]:
        if trip["stages"][0][1] <= now < settled_at(recording, trip):
            status[trip["order"]] = "ASSIGNED"
    for saved in recording["saved"]:
        if saved["time"] <= now and saved["status"] != "NEW":
            status[saved["order"]] = saved["status"]
    arrived = [entry["order"] for entry in recording["received"]
               if entry["time"] <= now]
    return {
        "waiting": [order for order, state in status.items()
                    if state == "NEW"],
        "complete": sum(state == "COMPLETE" for state in status.values()),
        # From the stations' own lists, not from the database.
        "twice": len(arrived) - len(set(arrived)),
    }


def station_at(recording: dict, name: str, now: float) -> str:
    lights = {"ready": True, "blocked": False}
    for change in recording["lights"]:
        if change["station"] == name and change["time"] <= now:
            lights[change["light"]] = change["on"]
    if lights["blocked"]:
        return "BLOCKED"
    return "READY" if lights["ready"] else "TRANSFER"


# ------------------------------------------------------------------ drawing


def draw_frame(recording: dict, now: float):
    from PIL import Image, ImageDraw, ImageFont

    # Drawn twice as big and made smaller, so the edges look smooth.
    image = Image.new("RGB", (WIDTH * 2, HEIGHT * 2), BACK)
    pen = ImageDraw.Draw(image)
    fonts = {size: ImageFont.load_default(size * 2)
             for size in (12, 13, 14, 15, 18, 24)}

    def text(x, y, words, size=14, color=TEXT, anchor="lm"):
        pen.text((x * 2, y * 2), str(words), color, fonts[size], anchor)

    def box(x, y, width, height, fill=None, outline=None, radius=8, line=1):
        pen.rounded_rectangle(
            (x * 2, y * 2, (x + width) * 2, (y + height) * 2),
            radius * 2, fill, outline, line * 2,
        )

    station_of = {entry["order"]: entry["station"]
                  for entry in recording["orders"]}
    orders = orders_at(recording, now)

    text(24, 32, "Factory fleet", 24)
    text(186, 34, "SIMULATED. No real robots or PLCs.", 15, ORANGE)
    text(WIDTH - 24, 34, f"{now:4.1f} s", 18, QUIET, "rm")

    # The orders that wait
    box(24, 66, 136, 306, PANEL, LINE)
    text(38, 88, "Orders waiting", 14, QUIET)
    for index, order in enumerate(orders["waiting"]):
        x, y = 38 + index % 2 * 56, 106 + index // 2 * 42
        box(x, y, 50, 34, BACK, BLUE, 6)
        text(x + 25, y + 17, f"{order} {station_of[order]}", 14, TEXT, "mm")

    # The stations
    colors = {"READY": GREEN, "TRANSFER": ORANGE, "BLOCKED": RED}
    for name, y in STATION_Y.items():
        state = station_at(recording, name, now)
        pen.line((440 * 2, (y + 34) * 2, STATION_X * 2, (y + 34) * 2),
                 LINE, 4)
        box(STATION_X, y - 50, 164, 100, PANEL, colors[state], 10, 3)
        text(STATION_X + 82, y - 20, f"Station {name}", 18, TEXT, "mm")
        text(STATION_X + 82, y + 14, state, 15, colors[state], "mm")

    # The robots
    for number, name in enumerate(recording["robots"], 1):
        robot = robot_at(recording, name, now)
        x, y = robot["place"]
        crashed = robot["doing"] == "CRASHED"
        color = RED if crashed else BLUE
        box(x - 24, y - 16, 48, 40, BACK, color, 9, 3)
        text(x, y + 4, f"R{number}", 15, color, "mm")
        if robot["order"] is not None:
            box(x - 17, y - 38, 34, 22, color, None, 5)
            text(x, y - 27, robot["order"], 13, BACK, "mm")
        if crashed:
            text(x, y + 46, "driver crashed", 13, RED, "mm")
        elif robot["doing"] in ("WAIT_TURN", "WAIT_READY"):
            text(x, y + 46, "waits", 12, QUIET, "mm")

    # What happened
    notes = [note for note in recording["notes"] if note["time"] <= now]
    box(24, 388, 584, 98, PANEL, LINE)
    if not notes:
        text(40, 412, "3 robots deliver 12 orders. One driver will be killed "
             "on purpose.", 14, QUIET)
    for index, note in enumerate(notes[-3:]):
        newest = index == len(notes[-3:]) - 1
        text(40, 410 + index * 27, f"{note['time']:.1f} s", 13, QUIET)
        text(84, 410 + index * 27, note["text"], 13,
             TEXT if newest else QUIET)

    # The counters
    box(620, 388, 256, 98, PANEL, LINE)
    text(684, 424, f"{orders['complete']}/{len(recording['orders'])}", 24,
         GREEN, "mm")
    text(684, 458, "complete", 14, QUIET, "mm")
    text(808, 424, orders["twice"], 24, RED if orders["twice"] else GREEN,
         "mm")
    text(808, 458, "delivered twice", 14, QUIET, "mm")
    return image.resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS)


def mix(back: str, front: str, part: float) -> str:
    """A color between two others, like "#1f2523"."""
    pairs = [(int(back[i:i + 2], 16), int(front[i:i + 2], 16))
             for i in (1, 3, 5)]
    return "#" + "".join(f"{round(a + (b - a) * part):02x}" for a, b in pairs)


def draw(recording: dict, picture: Path) -> None:
    from PIL import Image, ImageColor

    count = int(recording["end"] / FRAME_TIME) + 2
    frames = [draw_frame(recording, min(index * FRAME_TIME,
                                        recording["end"]))
              for index in range(count)]
    # All frames share the same colors, or they would flicker. The colors
    # with a meaning, and their soft edges, are always part of them.
    mixes = [BACK, PANEL, LINE, TEXT]
    for color in (TEXT, QUIET, GREEN, ORANGE, RED, BLUE):
        for back in (BACK, PANEL):
            mixes += [mix(back, color, part / 14) for part in range(1, 15)]
    colors = Image.new("P", (1, 1))
    values = [value for color in dict.fromkeys(mixes)
              for value in ImageColor.getrgb(color)]
    colors.putpalette(values + values[:3] * (256 - len(values) // 3))
    frames = [frame.quantize(palette=colors, dither=Image.Dither.NONE)
              for frame in frames]
    picture.parent.mkdir(exist_ok=True)
    frames[0].save(
        picture, save_all=True, append_images=frames[1:], loop=0,
        optimize=True,
        duration=[round(FRAME_TIME * 1000)] * (count - 1)
        + [round(LAST_FRAME * 1000)],
    )


if __name__ == "__main__":
    draw(json.loads(RECORDING.read_text()), PICTURE)
    print(f"[simulated] {PICTURE} "
          f"({PICTURE.stat().st_size / 1_000_000:.1f} MB)")
