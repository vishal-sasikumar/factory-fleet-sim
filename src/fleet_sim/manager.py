"""The fleet manager: gives orders to the robot and tracks the result."""

from fleet_sim.handoff import Handoff, Stage
from fleet_sim.orders import Order
from fleet_sim.robot import Robot


class FleetManager:
    """There is one robot, so there is no choosing or queueing yet."""

    def __init__(self, robot: Robot) -> None:
        self.robot = robot

    async def run_order(self, order: Order) -> Handoff:
        """Run one order, record how it ended, and return the details."""
        order.assign()
        handoff = await self.robot.deliver(order.order_id, order.quantity)
        order.delivered = handoff.delivered
        if handoff.stage is Stage.FINISHED:
            order.complete()
        else:
            order.fail(handoff.failure_reason)
        return handoff
