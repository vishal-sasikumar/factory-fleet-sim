"""Modbus addresses shared by the robot and the station."""

DEVICE_ID = 1

# Coils: the robot writes, the station reads.
COIL_DOCKED = 0

# Discrete inputs: the station sets, the robot can only read.
DI_READY = 0
DI_DONE = 1

# Holding registers: the robot writes, the station reads.
HR_ORDER_ID = 0
HR_QUANTITY = 1

# Input registers: the station sets, the robot can only read.
IR_PARTS_RECEIVED = 0
IR_COMPLETED_ORDER_ID = 1
