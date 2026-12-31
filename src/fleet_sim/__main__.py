"""Demo: one good simulated delivery, then one with a wrong count."""

import asyncio

from fleet_sim.handoff import Handoff
from fleet_sim.manager import FleetManager
from fleet_sim.orders import Order
from fleet_sim.robot import Robot
from fleet_sim.station import Station


def print_result(order: Order, handoff: Handoff) -> None:
    print(f"[simulated] order {order.order_id}: {order.status.value}")
    next_stages = handoff.history[1:]
    for (stage, start), (_, end) in zip(handoff.history, next_stages):
        print(f"    {stage.value:<11}{end - start:.2f} s")
    print(f"    delivered: {order.delivered.value}")
    if order.failure_reason:
        print(f"    reason: {order.failure_reason}")


async def run_demo(order: Order, count_error: int = 0) -> None:
    async with Station(port=0, count_error=count_error) as station:
        manager = FleetManager(Robot("robot-1", port=station.port))
        handoff = await manager.run_order(order)
    print_result(order, handoff)


async def main() -> None:
    await run_demo(Order(order_id=1, quantity=5))
    await run_demo(Order(order_id=2, quantity=8), count_error=-1)


asyncio.run(main())
