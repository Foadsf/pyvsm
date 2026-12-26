"""Clean-room error hierarchy for pyvsm.

All errors derive from :class:`PyvsmError`. No internal symbol names,
addresses, or disassembly are referenced here.
"""


class PyvsmError(Exception):
    """Base error for all pyvsm failures."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class ContainerError(PyvsmError):
    """Raised by :mod:`pyvsm.container` for malformed or unreadable containers."""


class ValidationError(PyvsmError):
    """Raised by :mod:`pyvsm.netlist.validate` for invalid netlist graphs."""


class KernelError(PyvsmError):
    """Raised by :mod:`pyvsm.kernel.simulator` for bounded-run violations."""


class DeviceError(PyvsmError):
    """Raised by device models, the I2C bus, or the VSM adapter."""


class CLIError(PyvsmError):
    """Raised by :mod:`pyvsm.cli` for argument or runner failures."""
