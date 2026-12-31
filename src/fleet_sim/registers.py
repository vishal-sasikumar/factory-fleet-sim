"""Modbus addresses shared by the robot and the station."""

DEVICE_ID = 1

# Coils: the robot writes, the station reads.
COIL_DOCKED = 0
COIL_RESET = 1  # only the operator writes this one

# Discrete inputs: the station sets, the robot can only read.
DI_READY = 0
DI_DONE = 1
DI_FAULT = 2  # the docked robot disappeared, an operator must reset

# Holding registers: the robot writes, the station reads.
HR_ORDER_ID = 0
HR_QUANTITY = 1
HR_HEARTBEAT = 2  # keeps changing while a robot is docked

# Input registers: the station sets, the robot can only read.
IR_PARTS_RECEIVED = 0
IR_COMPLETED_ORDER_ID = 1

# The station's memory. A normal reset does not clear these four.
IR_BOOT_ID = 2  # a new random number every time the station starts
IR_COMPLETED_COUNT = 3  # goes up by 1 after every completed transfer
IR_LAST_ORDER_ID = 4
IR_LAST_QUANTITY = 5
