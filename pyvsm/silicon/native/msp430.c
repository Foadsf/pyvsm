/* Instructions of the MSP430, see docs/NATIVE_CORE.md. GPL-3.0-or-later.
 *
 * The reference is MSP430Core in msp430_core.py. This file runs what touches only registers, RAM and flash,
 * and reads the peripheral registers that a read does not change. Other reads and all writes below 0x200 go
 * to Python one by one (PV_LOAD, PV_STORE), rare instructions as a whole (PV_BAIL). */
#include "pvcore.h"

enum { PV_LOOK = 5 };           /* done, but interrupts or a sleep mode have to be looked at */
enum { LOADED = 1, STORED = 2 };
enum { SR_C = 1, SR_Z = 2, SR_N = 4, SR_V = 0x100, SR_FLAGS = 0x107 };

#define IO_END 0x200u
#define WDTCTL 0x120u
#define NOWHERE 0xFFFFFFFFu

typedef struct {
    /* in and out, packed by native/msp430.py */
    int64_t cycles, limit, skip;
    uint32_t r[16];
    uint32_t ready, value, blocked, p1_ext, p2_ext, returns;
    uint32_t address, size, data;       /* of an access that Python has to make */
    uint32_t ram_end;
    uint8_t *mem;               /* 65536 bytes */
    const uint8_t *plain;       /* IO_END: a byte (below 0x100) or word (from there) that is read like memory */
    const uint8_t *marks;       /* one bit for each word with a breakpoint, or NULL */
    /* an instruction that waits for its store */
    int64_t next_cycles, next_skip;
    uint32_t next_r[16], next_why;
} Msp;

PV_API size_t pv_msp430_size(void)
{
    return sizeof(Msp);
}

static inline uint32_t word_at(const uint8_t *mem, uint32_t at)
{
    return pv_load(mem + (at & 0xFFFE), 2);
}

/* Whether only Python can tell what is read there. */
static inline int asks(const Msp *s, uint32_t at, int byte)
{
    if (at >= IO_END)
        return 0;
    if (!byte) {
        at &= 0xFFFE;
        if (at >= 0x100)
            return !s->plain[at];
        return asks(s, at, 1) || asks(s, at + 1, 1);
    }
    if (at >= 0x100)
        return 1;
    if (at == 0x20 || at == 0x28)       /* PxIN: after an output the circuit answers first */
        return s->blocked != 0;
    return !s->plain[at];
}

static inline uint32_t port_in(const Msp *s, uint32_t at)
{
    uint32_t ext = at == 0x20 ? s->p1_ext : s->p2_ext, dir = s->mem[at + 2];
    return (s->mem[at + 1] & dir) | (ext & ~dir & 0xFF);
}

static inline uint32_t plain_read(const Msp *s, uint32_t at, int byte)
{
    if (byte)
        return at == 0x20 || at == 0x28 ? port_in(s, at) : s->mem[at];
    at &= 0xFFFE;
    if (at == 0x20 || at == 0x28)
        return port_in(s, at) | (uint32_t)s->mem[at + 1] << 8;
    return word_at(s->mem, at);
}

/* Memory and peripheral registers can be written here; flash, the RAM that is not there and WDTCTL cannot:
 * a wrong password there resets the chip. Looked at before anything is read. */
static inline int writable(const Msp *s, uint32_t at, int byte)
{
    if (!byte)
        at &= 0xFFFE;
    return at >= IO_END ? at < s->ram_end : (at & 0xFFFE) != WDTCTL;
}

/* Runs until s->limit. An instruction that Python has to help with has had no effect when this returns. */
PV_API int pv_msp430_run(Msp *s)
{
    uint8_t *const m = s->mem;
    const uint8_t *const marks = s->marks;
    uint32_t *const r = s->r;

    if (s->ready & STORED) {            /* Python has written: the instruction is complete */
        memcpy(r, s->next_r, sizeof s->next_r);
        s->cycles = s->next_cycles;
        s->skip = s->next_skip;
        s->ready = 0;
        if (s->next_why != PV_LIMIT)
            return (int)s->next_why;
    }

    while (s->cycles < s->limit) {
        uint32_t pc = r[0], npc, ins, op, byte, mask, sign, sr, cost = 0;
        uint32_t src = 0, dst = 0, value = 0, inc_reg = NOWHERE, inc_value = 0;
        uint32_t src_at = NOWHERE, dst_at = NOWHERE, out_at = NOWHERE, out_byte = 0;
        uint32_t reg, mode, dreg = NOWHERE, new_dreg = 0, new_sp = NOWHERE, new_pc;
        int why = PV_LIMIT, have_dreg = 0, write_dst = 0, reads_dst = 0, returned = 0;
        int64_t cycles = s->cycles;

        if (pc & 1 || pc < IO_END || pc > 0xFFF8)
            return PV_BAIL;
        if (marks && marks[pc >> 4] >> (pc >> 1 & 7) & 1 && (int64_t)pc != s->skip)
            return PV_BREAK;
        ins = word_at(m, pc);
        npc = pc + 2;
        op = ins >> 12;
        sr = r[2];

#define REG(n) ((n) == inc_reg ? inc_value : (n) == 0 ? npc : r[n])
#define FETCH(into) do { (into) = word_at(m, npc); npc = (npc + 2) & 0xFFFF; } while (0)
#define FLAGS(result, carry, overflow) do { \
        value = (result) & mask; \
        sr = (sr & ~(uint32_t)SR_FLAGS) | ((carry) ? SR_C : 0) | (value ? 0 : SR_Z) | (value & sign ? SR_N : 0) \
             | ((overflow) ? SR_V : 0); \
    } while (0)

        if (op == 2 || op == 3) {
            uint32_t n = sr >> 2 & 1, z = sr >> 1 & 1, c = sr & 1, v = sr >> 8 & 1, take;
            switch (ins >> 10 & 7) {
            case 0: take = !z; break;
            case 1: take = z; break;
            case 2: take = !c; break;
            case 3: take = c; break;
            case 4: take = n; break;
            case 5: take = n == v; break;
            case 6: take = n != v; break;
            default: take = 1; break;
            }
            cost = 2;
            if (take) {
                uint32_t offset = ins & 0x3FF;
                npc = (npc + 2 * offset - (offset & 0x200 ? 0x800u : 0u)) & 0xFFFF;
                if (npc == pc) {        /* JMP $: only an interrupt ends it */
                    int64_t half = (s->limit - cycles + 1) / 2;
                    r[0] = npc;
                    s->cycles = cycles + 2 * (half > 1 ? half : 1);
                    if (s->skip == (int64_t)pc)
                        s->skip = -1;
                    continue;
                }
            }
            goto commit;
        }
        if (op == 0)
            return PV_BAIL;

        byte = ins >> 6 & 1;
        mask = byte ? 0xFF : 0xFFFF;
        sign = byte ? 0x80 : 0x8000;

        if (op == 1) {
            uint32_t single = ins >> 7 & 7;
            reg = ins & 15;
            mode = ins >> 4 & 3;
            if (ins >> 10 & 3 || single == 7 || (byte && (single == 1 || single == 3 || single >= 5)))
                return PV_BAIL;
            if (single == 6) {          /* RETI */
                uint32_t sp = r[1];
                if (sp < IO_END || sp > 0xFFFC)
                    return PV_BAIL;
                sr = word_at(m, sp);
                npc = word_at(m, sp + 2);
                new_sp = (sp + 4) & 0xFFFF;
                cost = 5;
                returned = 1;
                why = PV_LOOK;
                goto commit;
            }
        } else {
            if (op == 10)               /* DADD */
                return PV_BAIL;
            reg = ins >> 8 & 15;
            mode = ins >> 4 & 3;
        }

        /* the source, or the only operand */
        if (reg == 3) {
            src = mode == 3 ? mask : mode;
        } else if (reg == 2 && mode > 1) {
            src = 4u << (mode - 2);
        } else if (mode == 0) {
            src = REG(reg) & mask;
        } else if (mode == 1) {
            uint32_t base = reg == 2 ? 0 : REG(reg), offset;
            FETCH(offset);
            src_at = (base + offset) & 0xFFFF;
            cost = 2;
        } else {
            src_at = REG(reg);
            cost = 1;
            if (mode == 3) {
                uint32_t next = (src_at + (byte && reg > 1 ? 1 : 2)) & 0xFFFF;
                if (reg == 0)
                    npc = next;
                else {
                    inc_reg = reg;
                    inc_value = next;
                }
            }
        }

        if (op == 1) {
            uint32_t single = ins >> 7 & 7;
            if (src_at == NOWHERE && single < 4 && (reg == 0 || reg == 2 || reg == 3))
                return PV_BAIL;
            if (single >= 4) {          /* PUSH and CALL write below the stack pointer */
                new_sp = (REG(1) - 2) & 0xFFFF;
                if (new_sp < IO_END || !writable(s, new_sp, 0))
                    return PV_BAIL;
            } else if (src_at != NOWHERE && !writable(s, src_at, (int)byte)) {
                return PV_BAIL;
            }
            if (src_at != NOWHERE && asks(s, src_at, (int)byte)) {
                if (!(s->ready & LOADED)) {
                    s->address = src_at;
                    s->size = byte ? 1 : 2;
                    r[0] = pc;
                    return PV_LOAD;
                }
                src = s->value & mask;
            } else if (src_at != NOWHERE) {
                src = plain_read(s, src_at, (int)byte);
            }
            if (single >= 4) {          /* PUSH and CALL */
                out_at = new_sp;
                if (single == 4) {
                    value = src;
                    cost += 3;
                } else {
                    value = npc;
                    npc = src;
                    cost = 4 + (mode != 2 ? cost : 0);
                }
                goto commit;
            }
            if (single == 0) {
                FLAGS(src >> 1 | (sr & SR_C ? sign : 0), src & 1, 0);
            } else if (single == 1) {
                value = (src >> 8 | (src << 8 & 0xFF00)) & 0xFFFF;
            } else if (single == 2) {
                FLAGS(src >> 1 | (src & sign), src & 1, 0);
            } else {
                mask = 0xFFFF;
                sign = 0x8000;
                FLAGS((src & 0xFF) | (src & 0x80 ? 0xFF00u : 0u), (src & 0xFF) != 0, 0);
            }
            if (src_at == NOWHERE) {
                dreg = reg;
                new_dreg = value;
                have_dreg = 1;
                cost = 1;
            } else {
                out_at = src_at;
                out_byte = byte;
                cost += 2;
            }
        } else {
            dreg = ins & 15;
            reads_dst = op != 4;
            write_dst = op != 9 && op != 11;
            if (ins >> 7 & 1) {
                uint32_t base = dreg == 2 ? 0 : REG(dreg), offset;
                FETCH(offset);
                dst_at = (base + offset) & 0xFFFF;
                cost += 4;
            } else {
                cost += dreg == 0 ? 2 : 1;
            }
            if (dst_at != NOWHERE && write_dst && !writable(s, dst_at, (int)byte))
                return PV_BAIL;
            /* Only one read may need Python, and one before it must not be of a peripheral. */
            if (dst_at != NOWHERE && reads_dst && asks(s, dst_at, (int)byte)) {
                if (src_at != NOWHERE && src_at < IO_END)
                    return PV_BAIL;
                if (!(s->ready & LOADED)) {
                    s->address = dst_at;
                    s->size = byte ? 1 : 2;
                    r[0] = pc;
                    return PV_LOAD;
                }
                dst = s->value & mask;
                if (src_at != NOWHERE)
                    src = plain_read(s, src_at, (int)byte);
            } else {
                if (src_at != NOWHERE && asks(s, src_at, (int)byte)) {
                    if (!(s->ready & LOADED)) {
                        s->address = src_at;
                        s->size = byte ? 1 : 2;
                        r[0] = pc;
                        return PV_LOAD;
                    }
                    src = s->value & mask;
                } else if (src_at != NOWHERE) {
                    src = plain_read(s, src_at, (int)byte);
                }
                if (dst_at == NOWHERE)
                    dst = REG(dreg) & mask;
                else if (reads_dst)
                    dst = plain_read(s, dst_at, (int)byte);
            }
            switch (op) {
            case 4: value = src; break;
            case 5:
            case 6: {
                uint32_t total = dst + src + (op == 6 ? sr & SR_C : 0);
                FLAGS(total, total > mask, ~(dst ^ src) & (dst ^ total) & sign);
                break;
            }
            case 7:
            case 8:
            case 9: {
                uint32_t total = dst + (~src & mask) + (op == 7 ? sr & SR_C : 1);
                FLAGS(total, total > mask, (dst ^ src) & (dst ^ total) & sign);
                break;
            }
            case 11:
            case 15: FLAGS(dst & src, (dst & src) != 0, 0); break;
            case 12: value = dst & ~src; break;
            case 13: value = dst | src; break;
            default: FLAGS(dst ^ src, (dst ^ src) != 0, dst & src & sign); break;
            }
            if (write_dst) {
                value &= mask;
                if (dst_at != NOWHERE) {
                    out_at = dst_at;
                    out_byte = byte;
                } else {
                    if (dreg == 2 && (sr ^ value) & ~(uint32_t)SR_FLAGS)
                        why = PV_LOOK;
                    if (dreg != 3) {
                        new_dreg = value;
                        have_dreg = 1;
                    }
                }
            }
        }

commit:
        if (out_at != NOWHERE && !out_byte)
            out_at &= 0xFFFE;
        {
            uint32_t next[16];
            memcpy(next, r, sizeof next);
            if (inc_reg != NOWHERE)
                next[inc_reg] = inc_value;
            if (new_sp != NOWHERE)
                next[1] = new_sp;
            next[2] = sr;
            new_pc = npc;
            if (have_dreg) {
                if (dreg == 0)
                    new_pc = new_dreg;
                else
                    next[dreg] = new_dreg;
            }
            next[0] = new_pc & 0xFFFE;
            if (returned)
                s->returns++;
            if (out_at != NOWHERE && out_at < IO_END) {
                s->address = out_at;
                s->size = out_byte ? 1 : 2;
                s->data = value;
                memcpy(s->next_r, next, sizeof next);
                s->next_cycles = cycles + cost;
                s->next_skip = s->skip == (int64_t)pc ? -1 : s->skip;
                s->next_why = (uint32_t)why;
                r[0] = pc;
                return PV_STORE;
            }
            if (out_at != NOWHERE)
                pv_store(m + out_at, value, out_byte ? 1 : 2);
            memcpy(r, next, sizeof next);
        }
        s->ready = 0;
        s->cycles = cycles + cost;
        if (s->skip == (int64_t)pc)
            s->skip = -1;
        if (why != PV_LIMIT)
            return why;
    }
    return PV_LIMIT;
#undef REG
#undef FETCH
#undef FLAGS
}
