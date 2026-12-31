"""Station health: stop sending robots to a station that keeps failing.

This pattern is called a circuit breaker, like the switch in a fuse box.
"""

from enum import Enum


class Health(Enum):
    OK = "OK"  # take orders as normal
    PAUSED = "PAUSED"  # take no orders, check again later
    TESTING = "TESTING"  # try exactly one order
    GIVEN_UP = "GIVEN_UP"  # still broken, leave its orders waiting


class StationHealth:
    """Times are passed in, so the tests do not have to wait."""

    MAX_FAILURES = 3  # in a row, before a pause
    MAX_CHECKS = 3  # failed checks in a row, before giving up

    def __init__(self, pause: float) -> None:
        self.pause = pause
        self.gives_up = True  # False: keep checking for ever
        self.state = Health.OK
        self._failures = 0
        self._failed_checks = 0
        self._check_at = 0.0
        self._test_order_taken = False

    @property
    def takes_orders(self) -> bool:
        if self.state is Health.TESTING:
            return not self._test_order_taken
        return self.state is Health.OK

    def order_taken(self) -> None:
        self._test_order_taken = True  # only matters while TESTING

    def check_is_due(self, now: float) -> bool:
        return self.state is Health.PAUSED and now >= self._check_at

    def record_check(self, ready: bool, now: float) -> None:
        """Save the result of looking at the station without an order."""
        if ready:
            self.state = Health.TESTING
            self._test_order_taken = False
        else:
            self._still_broken(now)

    def record_success(self) -> None:
        self.state = Health.OK
        self._failures = 0
        self._failed_checks = 0

    def record_failure(self, now: float) -> None:
        self._failures += 1
        if self.state is Health.TESTING:
            self._still_broken(now)
        elif self.state is Health.OK and self._failures >= self.MAX_FAILURES:
            self.state = Health.PAUSED
            self._check_at = now + self.pause

    def _still_broken(self, now: float) -> None:
        self._failed_checks += 1
        if self.gives_up and self._failed_checks >= self.MAX_CHECKS:
            self.state = Health.GIVEN_UP
        else:
            self.state = Health.PAUSED
            self._check_at = now + self.pause
