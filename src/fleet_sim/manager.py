"""The fleet manager: gives orders to the robot and tracks the result."""

from fleet_sim.orders import Order
from fleet_sim.robot import HandoffError, Robot


class FleetManager:
    """Step 1 has one robot, so there is no choosing or queueing yet."""

    def __init__(self, robot: Robot) -> None:
        self.robot = robot

    async def run_order(self, order: Order) -> None:
        """Run one order and record whether it ended COMPLETE or FAILED."""
        order.assign()
        try:
            await self.robot.deliver(order.order_id, order.quantity)
        except HandoffError as error:
            order.fail(str(error))
        else:
            order.complete()
