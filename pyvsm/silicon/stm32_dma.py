"""The DMA controllers of the STM32F1 (channels) and F4 (streams).

A peripheral asks for a transfer with one of its flags or, for the timers, with an event; the controller moves one
item at once, which takes no time here. The request maps are fixed in the chips. Where they come from: F1 from RM0041
table 54 (the F100, whose DMA1 is the same), F401 from RM0368 tables 28 and 29, F405 from AN4031 tables 1 and 2 (the F427,
whose units it has in part), and what the F411 has beyond those from stm32-data, which is made from ST's own files. The F4 FIFO is not
timed: it only packs the items, so memory gets the same bytes as on the chip. Bursts only change the order on the
bus and are ignored.
"""

from __future__ import annotations

from .stm32_exti import _Plain

# F1: the requests of each channel of DMA1
F1_REQUESTS = ("ADC1 TIM2_CH3 TIM4_CH1", "SPI1_RX USART3_TX TIM1_CH1 TIM2_UP TIM3_CH3", "SPI1_TX USART3_RX TIM1_CH2 TIM3_CH4 TIM3_UP",
               "SPI2_RX USART1_TX I2C2_TX TIM1_CH4 TIM4_CH2", "SPI2_TX USART1_RX I2C2_RX TIM1_UP TIM2_CH1 TIM4_CH3",
               "USART2_RX I2C1_TX TIM1_CH3 TIM3_CH1", "USART2_TX I2C1_RX TIM2_CH2 TIM2_CH4 TIM4_UP")

# F4: for each channel, "stream:request[,request]"
_F4_DMA1 = ("0:SPI3_RX 2:SPI3_RX 3:SPI2_RX 4:SPI2_TX 5:SPI3_TX 7:SPI3_TX",
            "0:I2C1_RX 2:TIM7_UP 4:TIM7_UP 5:I2C1_RX 6:I2C1_TX 7:I2C1_TX",
            "0:TIM4_CH1 3:TIM4_CH2 6:TIM4_UP 7:TIM4_CH3",
            "1:TIM2_UP,TIM2_CH3 2:I2C3_RX 4:I2C3_TX 5:TIM2_CH1 6:TIM2_CH2,TIM2_CH4 7:TIM2_UP,TIM2_CH4",
            "0:UART5_RX 1:USART3_RX 2:UART4_RX 3:USART3_TX 4:UART4_TX 5:USART2_RX 6:USART2_TX 7:UART5_TX",
            "2:TIM3_CH4,TIM3_UP 4:TIM3_CH1 5:TIM3_CH2 7:TIM3_CH3",
            "0:TIM5_CH3,TIM5_UP 1:TIM5_CH4 2:TIM5_CH1 3:TIM5_CH4 4:TIM5_CH2 6:TIM5_UP",
            "1:TIM6_UP 2:I2C2_RX 3:I2C2_RX 4:USART3_TX 5:DAC1 6:DAC2 7:I2C2_TX")
_F4_DMA2 = ("0:ADC1 2:TIM8_CH1,TIM8_CH2,TIM8_CH3 4:ADC1 6:TIM1_CH1,TIM1_CH2,TIM1_CH3",
            "2:ADC2 3:ADC2",
            "0:ADC3 1:ADC3 3:SPI5_RX 4:SPI5_TX",
            "0:SPI1_RX 2:SPI1_RX 3:SPI1_TX 5:SPI1_TX",
            "0:SPI4_RX 1:SPI4_TX 2:USART1_RX 5:USART1_RX 7:USART1_TX",
            "1:USART6_RX 2:USART6_RX 3:SPI4_RX 4:SPI4_TX 5:SPI5_TX 6:USART6_TX 7:USART6_TX",
            "1:TIM1_CH1 2:TIM1_CH2 3:TIM1_CH1 4:TIM1_CH4 5:TIM1_UP 6:TIM1_CH3",
            "1:TIM8_UP 2:TIM8_CH1 3:TIM8_CH2 4:TIM8_CH3 7:TIM8_CH4")


def _f4_map(table) -> dict[tuple[int, int], tuple[str, ...]]:
    return {(int(stream), channel): tuple(names.split(",")) for channel, line in enumerate(table)
            for stream, names in (item.split(":") for item in line.split())}


F4_REQUESTS = {"DMA1": _f4_map(_F4_DMA1), "DMA2": _f4_map(_F4_DMA2)}
# What the later chips have in addition: (stream, channel) -> request
_LATER = {"DMA1": {(1, 1): ("I2C3_RX",), (5, 6): ("I2C3_TX",)}, "DMA2": {}}
MORE_REQUESTS = {"STM32F401": _LATER,
                 "STM32F411": {"DMA1": {**_LATER["DMA1"], (1, 0): ("I2C1_TX",), (7, 6): ("USART2_RX",)},
                               "DMA2": {(2, 2): ("SPI1_TX",), (4, 4): ("SPI4_RX",), (5, 7): ("SPI5_RX",), (6, 7): ("SPI5_TX",)}}}

TE, HT, TC = 1, 2, 4            # the flags of a stream, as kept here


class Stream:
    def __init__(self) -> None:
        self.cr = self.ndtr = self.par = self.m0ar = self.m1ar = 0
        self.fcr = 0x21
        self.flags = 0
        self.total = self.done = 0          # items of a round, and those moved in this one
        self.pa = self.ma = 0
        self.polled = False                 # the program reads the flags or NDTR


class _Dma(_Plain):
    """What both kinds have: the streams, their transfers and interrupts."""
    count = 0
    IE = (0, 0, 0)                          # the bits of TEIE, HTIE and TCIE

    def reset(self) -> None:
        super().reset()
        self.cr2 = 0                        # 1 while a flag is up: then the refresh asks for the interrupts
        self.streams = [Stream() for _ in range(self.count)]

    # Registers shared by name -------------------------------------------------
    def enabled(self, stream: Stream) -> bool:
        return bool(stream.cr & 1)

    def request(self) -> tuple:
        te, ht, tc = self.IE
        if not any([s.flags for s in self.streams]):
            self.cr2 = 0
            return ()
        return tuple(bool(s.flags & TE and s.cr & te or s.flags & HT and s.cr & ht or s.flags & TC and s.cr & tc) for s in self.streams)

    def _begin(self, stream: Stream) -> None:
        stream.total, stream.done = stream.ndtr, 0
        stream.pa, stream.ma = stream.par, self.memory(stream)
        self.core.dma_changed()

    def memory(self, stream: Stream) -> int:
        return stream.m0ar

    # Transfers -----------------------------------------------------------------
    def serve(self) -> bool:
        """One item for every stream whose request is up; whether anything moved."""
        moved = False
        for index, stream in enumerate(self.streams):
            if not self.enabled(stream) or not stream.ndtr:
                continue
            if self.to_memory_only(stream):                 # memory to memory: as fast as the bus goes, all of it here
                while stream.ndtr and self.enabled(stream):
                    self.transfer(stream)
                moved = True
                continue
            for name in self.requests(index, stream):
                if self.core.dma_pending(name):
                    self.core.dma_taken(name)
                    self.transfer(stream)
                    moved = True
                    break
        return moved

    def to_memory_only(self, stream: Stream) -> bool:
        raise NotImplementedError

    def requests(self, index: int, stream: Stream) -> tuple:
        raise NotImplementedError

    def sizes(self, stream: Stream) -> tuple[int, int, int, int, bool]:
        """(bytes on the peripheral side, on the memory side, steps of the two addresses, memory is the source)."""
        raise NotImplementedError

    def transfer(self, stream: Stream) -> None:
        psize, msize, pstep, mstep, out = self.sizes(stream)
        source, target = ((stream.ma, msize), (stream.pa, psize)) if out else ((stream.pa, psize), (stream.ma, msize))
        value = self._load(*source)
        if value is None or not self._store(*target, value):
            self.fail(stream)
            return
        stream.pa = stream.pa + pstep & 0xFFFFFFFF
        stream.ma = stream.ma + mstep & 0xFFFFFFFF
        self.count_off(stream, 1)

    def fail(self, stream: Stream) -> None:
        stream.flags |= TE
        self.cr2 = 1
        stream.cr &= ~1
        self.core.dma_changed()

    def count_off(self, stream: Stream, items: int) -> None:
        """`items` have moved: never past the end of a round."""
        stream.done += items
        stream.ndtr -= items
        if stream.done >= (stream.total + 1) // 2 > stream.done - items:
            stream.flags |= HT
            self.cr2 = 1
        if not stream.ndtr:
            stream.flags |= TC
            self.cr2 = 1
            self.round_over(stream)

    def round_over(self, stream: Stream) -> None:
        raise NotImplementedError

    def _load(self, address: int, size: int) -> int | None:
        core = self.core
        memory, offset = core._region(address, size)
        if memory is not None:
            return int.from_bytes(memory[offset:offset + size], "little")
        if not self.reaches(address):
            return None
        shift = 8 * (address & 3)
        try:                                                # no wait for the circuit from here
            value = core._bus_read(address & ~3, peek=core.is_input_register(address & ~3))
        except RuntimeError:
            return None
        return value >> shift & (1 << 8 * size) - 1

    def _store(self, address: int, size: int, value: int) -> bool:
        core = self.core
        value &= (1 << 8 * size) - 1
        memory, offset = core._region(address, size)
        if memory is not None:
            if memory is core.flash:
                return False
            memory[offset:offset + size] = value.to_bytes(size, "little")
            return True
        if not self.reaches(address):
            return False
        try:
            core.write(address, value, size)
        except RuntimeError:
            return False
        return True

    def reaches(self, address: int) -> bool:
        return 0x40000000 <= address < 0x60000000

    # Bulk transfers from a converter that runs on --------------------------------
    def stream_for(self, name: str) -> Stream | None:
        for index, stream in enumerate(self.streams):
            if self.enabled(stream) and stream.ndtr and name in self.requests(index, stream):
                return stream
        return None

    def push(self, stream: Stream, values: list[int], times: int) -> None:
        """`values`, `times` over, as if the data register had offered them one after the other."""
        psize, msize, _, mstep, _ = self.sizes(stream)
        size = psize if mstep == psize else msize
        items = len(values) * times
        if stream.cr & self.circular and not stream.cr & 0x40000 and items > 2 * stream.total:
            # Only the last round can be seen; those before leave nothing but the flags.
            skip = (items - stream.total) // stream.total * stream.total
            items -= skip
            stream.flags |= HT | TC
            self.cr2 = 1
        start = len(values) * times - items
        data = [v & (1 << 8 * size) - 1 for v in values]
        k = 0
        while k < items and self.enabled(stream) and stream.ndtr:
            n = min(items - k, stream.ndtr)
            memory, offset = self.core._region(stream.ma, size * (n if mstep else 1))
            if memory is None or memory is self.core.flash:
                self.fail(stream)
                return
            if stream.done < (stream.total + 1) // 2 < stream.done + n:
                n = (stream.total + 1) // 2 - stream.done
            first = (start + k) % len(data)
            chunk = (data[first:] + data * (n // len(data) + 1))[:n]
            block = b"".join(v.to_bytes(size, "little") for v in (chunk if mstep else chunk[-1:]))
            memory[offset:offset + len(block)] = block
            stream.ma += mstep * n
            k += n
            self.count_off(stream, n)


class F1Dma(_Dma):
    """DMA1 of the F103: seven channels, each with its requests."""
    count = 7
    irq = (11, 12, 13, 14, 15, 16, 17)
    name = "DMA1"
    IE = (8, 4, 2)
    circular = 0x20

    def requests(self, index: int, stream: Stream) -> tuple:
        return tuple(F1_REQUESTS[index].split())

    def to_memory_only(self, stream: Stream) -> bool:
        return bool(stream.cr & 0x4000)

    def sizes(self, stream: Stream):
        cr = stream.cr
        psize, msize = 1 << min(cr >> 8 & 3, 2), 1 << min(cr >> 10 & 3, 2)
        return psize, msize, psize if cr & 0x40 else 0, msize if cr & 0x80 else 0, bool(cr & 0x10)

    def reaches(self, address: int) -> bool:
        return 0x40000000 <= address < 0x40030000

    def round_over(self, stream: Stream) -> None:
        if stream.cr & 0x20 and not stream.cr & 0x4000:
            stream.ndtr, stream.done = stream.total, 0
            stream.pa, stream.ma = stream.par, stream.m0ar

    def steady(self, off: int) -> bool:
        return not self.core.converting()

    def read(self, off: int, peek: bool) -> int:
        if off == 0x00:
            if not peek:
                for stream in self.streams:
                    stream.polled = True
            value = 0
            for i, s in enumerate(self.streams):
                flags = (2 if s.flags & TC else 0) | (4 if s.flags & HT else 0) | (8 if s.flags & TE else 0)
                value |= (flags | bool(flags)) << 4 * i
            return value
        index, register = divmod(off - 8, 20)
        if off < 8 or index >= 7 or register > 12:
            return 0
        stream = self.streams[index]
        if register == 4 and not peek:
            stream.polled = True
        return (stream.cr, stream.ndtr, stream.par, stream.m0ar)[register // 4]

    def write(self, off: int, value: int) -> None:
        if off == 0x04:
            for i, stream in enumerate(self.streams):
                bits = value >> 4 * i & 15
                if bits & 1:
                    bits = 15
                stream.flags &= ~((TC if bits & 2 else 0) | (HT if bits & 4 else 0) | (TE if bits & 8 else 0))
            return
        index, register = divmod(off - 8, 20)
        if off < 8 or index >= 7 or register > 12:
            return
        stream = self.streams[index]
        if register == 0:
            old, stream.cr = stream.cr, value & 0x7FFF
            if value & 1 and not old & 1:
                self._begin(stream)
            elif old & 1 != value & 1:
                self.core.dma_changed()
        elif stream.cr & 1:
            self.core.note(f"{self.name}: channel {index + 1} is enabled, so its count and addresses cannot be written")
        elif register == 4:
            stream.ndtr = value & 0xFFFF
        elif register == 8:
            stream.par = value
        else:
            stream.m0ar = value


class F4Dma(_Dma):
    """DMA1 or DMA2 of the F4: eight streams with a choice of eight requests each."""
    count = 8
    irq = (11, 12, 13, 14, 15, 16, 17, 47)
    name = "DMA1"
    IE = (4, 8, 16)
    circular = 0x100
    FLAG_AT = (0, 6, 16, 22)

    def requests(self, index: int, stream: Stream) -> tuple:
        place = index, stream.cr >> 25 & 7
        more = MORE_REQUESTS.get(self.core.chip.name[:9])
        return F4_REQUESTS[self.name].get(place) or more and more[self.name].get(place) or ()

    def to_memory_only(self, stream: Stream) -> bool:
        return stream.cr >> 6 & 3 == 2

    def memory(self, stream: Stream) -> int:
        return stream.m1ar if stream.cr & 0x80000 else stream.m0ar

    def sizes(self, stream: Stream):
        cr = stream.cr
        psize = 1 << min(cr >> 11 & 3, 2)
        msize = 1 << min(cr >> 13 & 3, 2) if stream.fcr & 4 or cr >> 6 & 3 == 2 else psize
        pstep = (4 if cr & 0x8000 else psize) if cr & 0x200 else 0
        if cr >> 6 & 3 == 2:                            # memory to memory: PAR is the source
            return psize, psize, pstep, psize if cr & 0x400 else 0, False
        # The FIFO packs: memory gets and gives the same bytes in the same order as the peripheral side.
        if cr & 0x400:
            return psize, psize, pstep, psize, cr >> 6 & 3 == 1
        return psize, psize if cr >> 6 & 3 == 0 else msize, pstep, 0, cr >> 6 & 3 == 1

    def reaches(self, address: int) -> bool:
        """DMA1 has no path to the AHB peripherals, such as the GPIO ports (RM0368 9.3, as in all of the family)."""
        return 0x40000000 <= address < (0x40020000 if self.name == "DMA1" else 0x60000000)

    def round_over(self, stream: Stream) -> None:
        if stream.cr & 0x40000:                         # double buffer: the other one is next, and it is circular
            stream.cr ^= 0x80000
        if stream.cr & 0x40100 and stream.cr >> 6 & 3 != 2:
            stream.ndtr, stream.done = stream.total, 0
            stream.pa, stream.ma = stream.par, self.memory(stream)
        else:
            stream.cr &= ~1
            self.core.dma_changed()

    def steady(self, off: int) -> bool:
        return not self.core.converting()

    def read(self, off: int, peek: bool) -> int:
        if off in (0x00, 0x04):
            value = 0
            for i in range(4):
                s = self.streams[i + off]
                if not peek:
                    s.polled = True
                value |= ((8 if s.flags & TE else 0) | (16 if s.flags & HT else 0) | (32 if s.flags & TC else 0)) << self.FLAG_AT[i]
            return value
        index, register = divmod(off - 0x10, 0x18)
        if off < 0x10 or index >= 8:
            return 0
        s = self.streams[index]
        if register == 4 and not peek:
            s.polled = True
        return (s.cr, s.ndtr, s.par, s.m0ar, s.m1ar, s.fcr | 0x20)[register // 4]

    def write(self, off: int, value: int) -> None:
        if off in (0x08, 0x0C):
            for i in range(4):
                bits = value >> self.FLAG_AT[i]
                self.streams[i + off - 8].flags &= ~((TE if bits & 8 else 0) | (HT if bits & 16 else 0) | (TC if bits & 32 else 0))
            return
        index, register = divmod(off - 0x10, 0x18)
        if off < 0x10 or index >= 8:
            return
        stream = self.streams[index]
        if register == 0:
            old = stream.cr
            if old & 1:             # while it runs only EN, the interrupts and, for a double buffer, little else change
                stream.cr = old & ~0x1F | value & 0x1F
                if not value & 1:
                    stream.flags |= TC              # switched off: what was moved is complete
                    self.cr2 = 1
                    self.core.dma_changed()
                return
            stream.cr = value & 0x0FEFFFFF
            if value & 1:
                if stream.flags:
                    self.core.note(f"{self.name}: a stream was enabled while its flags are still set; on the chip it does not start")
                    stream.cr &= ~1
                    return
                if value >> 6 & 3 == 2 and self.name == "DMA1":
                    self.core.note("DMA1 cannot copy from memory to memory; DMA2 can")
                    stream.cr &= ~1
                    return
                if not self.requests(index, stream) and value >> 6 & 3 != 2:
                    self.core.note(f"{self.name}: stream {index} has no request on channel {value >> 25 & 7}")
                if value & 0x20:
                    self.core.note(f"{self.name}: a peripheral as flow controller (SDIO) is not simulated")
                self._begin(stream)
            return
        if register == 12:
            if not stream.cr & 1 or stream.cr & 0x80000 == 0:
                stream.m0ar = value
            return
        if register == 16:
            if not stream.cr & 1 or stream.cr & 0x80000:
                stream.m1ar = value
            return
        if stream.cr & 1:
            self.core.note(f"{self.name}: stream {index} is enabled, so its count and addresses cannot be written")
        elif register == 4:
            stream.ndtr = value & 0xFFFF
        elif register == 8:
            stream.par = value
        elif register == 20:
            stream.fcr = value & 0xBF
