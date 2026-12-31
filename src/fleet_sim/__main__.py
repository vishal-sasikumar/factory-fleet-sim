"""Demo: one simulated robot delivers one order to one simulated station."""

import asyncio

from fleet_sim.manager import FleetManager
from fleet_sim.orders import Order
from fleet_sim.robot import Robot
from fleet_sim.station import Station


async def main() -> None:
    order = Order(order_id=1, quantity=5)
    print(f"[simulated] order {order.order_id}: {order.status.value}")
    async with Station(port=0) as station:
        manager = FleetManager(Robot("robot-1", port=station.port))
        await manager.run_order(order)
    print(f"[simulated] order {order.order_id}: {order.status.value}")
    if order.failure_reason:
        print(f"[simulated] reason: {order.failure_reason}")


asyncio.run(main())
