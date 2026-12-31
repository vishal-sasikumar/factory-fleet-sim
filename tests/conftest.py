"""Lets a test module run all its tests with both drivers."""

import pytest

from fleet_sim.cpp_robot import DRIVER


def pytest_generate_tests(metafunc):
    if "driver" in metafunc.fixturenames:
        drivers = ["python", "cpp"]
        if "docked_writes" in metafunc.fixturenames:
            drivers = ["python"]  # these change the Python client itself
        metafunc.parametrize("driver", drivers, indirect=True)


@pytest.fixture
def driver(request):
    """None for the Python driver, or the path of the C++ driver."""
    if request.param == "python":
        return None
    if not DRIVER.exists():
        pytest.skip("build the C++ driver first")
    return DRIVER
