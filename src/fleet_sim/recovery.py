"""Recovery: settle the orders that were running when the program stopped."""

import asyncio
import time

from pymodbus.client import AsyncModbusTcpClient
from pymodbus.exceptions import ModbusException

from fleet_sim import registers as reg
from fleet_sim.database import Database
from fleet_sim.docks import Dock
from fleet_sim.handoff import Delivered, StationMemory, TimeLimits, settle


async def recover_orders(
    database: Database, docks: dict[str, Dock], limits: TimeLimits
) -> list[int]:
    """Settle every order still marked ASSIGNED. Return their order IDs.

    Only call this while no robots are running, or it would take over orders
    that are still being delivered.
    """
    unfinished = await asyncio.to_thread(database.get_unfinished)
    for order, station, memory_before in unfinished:
        problem = "RECOVERY: the program stopped before docking"
        delivered = order.delivered
        if delivered is Delivered.UNKNOWN:
            problem = "RECOVERY: the program stopped while docked"
            memory_after = None
            if station in docks:
                memory_after = await ask_station(docks[station], limits)
            delivered = settle(
                order.order_id, order.quantity, memory_before, memory_after
            )
        order.end_attempt(delivered, problem)
        await asyncio.to_thread(database.save_result, order, problem, [])
    return [order.order_id for order, _, _ in unfinished]


async def station_is_ready(dock: Dock, limits: TimeLimits) -> bool:
    """Look at a station without sending an order to it."""
    client = AsyncModbusTcpClient(
        dock.host, port=dock.port, timeout=limits.request, retries=0
    )
    try:
        if not await client.connect():
            return False
        bits = await client.read_discrete_inputs(
            reg.DI_READY, device_id=reg.DEVICE_ID
        )
        return not bits.isError() and bits.bits[0]
    except ModbusException:
        return False
    finally:
        client.close()


async def ask_station(dock: Dock, limits: TimeLimits) -> StationMemory | None:
    """Read the station's memory, or return None if we cannot be sure."""
    client = AsyncModbusTcpClient(
        dock.host, port=dock.port, timeout=limits.request, retries=0
    )
    try:
        if not await client.connect():
            return None
        # A transfer may still be running. Wait until the station is either
        # ready again, or has noticed that the robot is lost.
        deadline = time.monotonic() + limits.recover
        while True:
            bits = await client.read_discrete_inputs(
                reg.DI_READY, count=3, device_id=reg.DEVICE_ID
            )
            if bits.isError():
                return None
            if bits.bits[reg.DI_READY] or bits.bits[reg.DI_FAULT]:
                break
            if time.monotonic() >= deadline:
                return None
            await asyncio.sleep(0.05)
        memory = await client.read_input_registers(
            reg.IR_BOOT_ID, count=4, device_id=reg.DEVICE_ID
        )
        return None if memory.isError() else StationMemory(*memory.registers)
    except ModbusException:
        return None
    finally:
        client.close()
