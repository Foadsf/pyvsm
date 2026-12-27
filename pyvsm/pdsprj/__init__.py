"""pyvsm: clean-room Python reimplementation of the clean-room .pdsprj container, schematic/library format readers, event kernel, and I2C peripherals.

Public API re-exports. All names are clean-room; no internal symbol names,
addresses, or disassembly are used.
"""

from .errors import (
    CLIError,
    ContainerError,
    DeviceError,
    KernelError,
    PyvsmError,
    ValidationError,
)

__version__ = "0.1.0"

__all__ = [
    "PyvsmError",
    "ContainerError",
    "ValidationError",
    "KernelError",
    "DeviceError",
    "CLIError",
    "__version__",
]
