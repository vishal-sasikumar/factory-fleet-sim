"""Commands for the operator: orders, held orders and stations."""

import argparse
import asyncio
import sqlite3
import sys
from pathlib import Path

from pymodbus.client import AsyncModbusTcpClient
from pymodbus.exceptions import ModbusException

from fleet_sim import registers as reg
from fleet_sim.database import Database


class OperatorError(Exception):
    """The command could not be done. The message says why."""


def list_held(database: Database) -> None:
    held = [row for row in database.get_orders() if row["status"] == "HELD"]
    if not held:
        print("No held orders.")
    for row in held:
        print(
            f"order {row['order_id']}: {row['quantity']} parts, "
            f"station {row['station']}, {row['robot']}"
        )
        print(f"    reason: {row['failure_reason']}")


def add_order(
    database: Database, order_id: int, quantity: int, station: str
) -> None:
    try:
        database.add_order(order_id, quantity, station)
    except sqlite3.IntegrityError as error:
        raise OperatorError(f"order refused: {error}") from error
    print(f"order {order_id}: added")


def answer(database: Database, order_id: int, delivered: bool) -> None:
    try:
        database.answer_held(order_id, delivered)
    except ValueError as error:
        raise OperatorError(str(error)) from error
    result = "COMPLETE" if delivered else "back in the queue"
    print(f"order {order_id}: {result}")


async def reset_station(
    database: Database, name: str, port: int, host: str = "127.0.0.1"
) -> None:
    """Reset a blocked station, then save that the operator did it."""
    client = AsyncModbusTcpClient(host, port=port, timeout=1, retries=0)
    try:
        if not await client.connect():
            raise OperatorError(f"could not connect to station {name}")
        if not await _has_fault(client):
            raise OperatorError(f"station {name} is not blocked")
        await client.write_coil(reg.COIL_RESET, True, device_id=reg.DEVICE_ID)
        try:
            async with asyncio.timeout(2):
                while await _has_fault(client):
                    await asyncio.sleep(0.05)
        except TimeoutError:
            raise OperatorError(f"station {name} did not reset") from None
    except ModbusException as error:
        raise OperatorError(f"connection problem: {error}") from error
    finally:
        client.close()
    await asyncio.to_thread(database.save_station_reset, name)
    print(f"station {name}: reset")


async def _has_fault(client: AsyncModbusTcpClient) -> bool:
    answer = await client.read_discrete_inputs(
        reg.DI_FAULT, device_id=reg.DEVICE_ID
    )
    if answer.isError():
        raise OperatorError(f"station refused the request: {answer}")
    return answer.bits[0]


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m fleet_sim.operator_cli", description=__doc__
    )
    parser.add_argument("--db", default="demo.db", help="database file")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("held", help="list the held orders")
    command = commands.add_parser("add-order", help="add a new order")
    command.add_argument("order_id", type=int)
    command.add_argument("quantity", type=int)
    command.add_argument("station")
    for name in ("delivered", "not-delivered"):
        command = commands.add_parser(name, help=f"the parts were {name}")
        command.add_argument("order_id", type=int)
    command = commands.add_parser("reset-station", help="unblock a station")
    command.add_argument("station")
    command.add_argument("--port", type=int, required=True)
    command.add_argument("--host", default="127.0.0.1")
    options = parser.parse_args(arguments)

    try:
        if not Path(options.db).exists():
            raise OperatorError(f"no database file: {options.db}")
        database = Database(options.db)
        if options.command == "held":
            list_held(database)
        elif options.command == "add-order":
            add_order(
                database, options.order_id, options.quantity, options.station
            )
        elif options.command == "reset-station":
            reply = input("Did you check that the dock is empty? (yes/no) ")
            if reply.strip().lower() != "yes":
                raise OperatorError("not reset, check the dock first")
            asyncio.run(
                reset_station(
                    database, options.station, options.port, options.host
                )
            )
        else:
            answer(database, options.order_id, options.command == "delivered")
    except OperatorError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
