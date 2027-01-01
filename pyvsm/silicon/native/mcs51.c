/* Instructions of the MCS-51, see docs/NATIVE_CORE.md. GPL-3.0-or-later.
 *
 * The reference is MCS51Core in pyvsm/mcu/mcs51_core.py. This file runs what touches only the internal RAM,
 * the external RAM, the code and the registers of the CPU, and reads those of the peripherals that a read
 * does not change. Everything else goes to Python as a whole instruction (PV_BAIL), before it has had any
 * effect. */
#include "pvcore.h"

enum { PV_RETI = 5 };       /* done, and the interrupt logic has to be told */

enum {
    SP = 0x81, DPL = 0x82, DPH = 0x83, PCON = 0x87, TCON = 0x88, TMOD = 0x89, TL0 = 0x8A, TH1 = 0x8D, SCON = 0x98,
    SBUF = 0x99, P2 = 0xA0, IE = 0xA8, IP = 0xB8, T2CON = 0xC8, T2MOD = 0xC9, RCAP2H = 0xCB, TL2 = 0xCC, TH2 = 0xCD,
    PSW = 0xD0, ACC = 0xE0, BREG = 0xF0
};
enum { CY = 0x80, AC = 0x40, OV = 0x04 };

typedef struct {
    /* in and out, packed by native/mcs51.py */
    int64_t cycles, limit, flags_until;     /* until then no timer sets a flag that TCON or T2CON would show */
    int64_t skip;
    uint32_t pc, blocked;                   /* blocked: after an output the circuit answers first */
    uint32_t pins, timer2, xram_there, noted_ports, iram_size, unused;
    const uint8_t *rom;         /* 65536 */
    uint8_t *iram;              /* iram_size */
    uint8_t *sfr;               /* 128 */
    uint8_t *xram;              /* 65536 */
    const uint8_t *marks;       /* one bit for each address with a breakpoint, or NULL */
} Mcs;

PV_API size_t pv_mcs51_size(void)
{
    return sizeof(Mcs);
}

static inline uint32_t parity(uint32_t v)
{
    v ^= v >> 4;
    return 0x6996u >> (v & 15) & 1;
}

static inline int is_port(uint32_t at)
{
    return (at & 0xCF) == 0x80;             /* 0x80, 0x90, 0xA0, 0xB0 */
}

static inline int timed(const Mcs *s, uint32_t at)
{
    return (at >= TCON && at <= TH1) || (s->timer2 && at >= T2CON && at <= TH2);
}

/* Whether a direct address can be read here. `latch`: the instruction reads the port latch, not the pins. */
static inline int readable(const Mcs *s, uint32_t at, int latch, int64_t cycles)
{
    if (at < 0x80)
        return 1;
    if (is_port(at))
        return latch || !s->blocked;
    if (at == SBUF)
        return 0;
    if (timed(s, at)) {                     /* the counts are computed when they are asked for */
        if ((at >= TL0 && at <= TH1) || at == TL2 || at == TH2)
            return 0;
        return cycles < s->flags_until;
    }
    return 1;
}

static inline uint32_t read_at(const Mcs *s, uint32_t at, int latch)
{
    if (at < 0x80)
        return s->iram[at];
    if (is_port(at) && !latch)
        return s->sfr[at - 0x80] & s->pins >> ((at >> 4 & 3) * 8);
    return s->sfr[at - 0x80];
}

/* Whether writing `value` to a direct address is something that can be done here. */
static inline int writable(const Mcs *s, uint32_t at, uint32_t value)
{
    if (at < 0x80)
        return 1;
    if (is_port(at))        /* only a change has consequences, and a port that the chip lacks */
        return s->sfr[at - 0x80] == value && !(s->noted_ports >> (at >> 4 & 3) & 1);
    return !(at == SBUF || at == SCON || at == IE || at == IP || at == PCON || timed(s, at));
}

static inline void write_at(Mcs *s, uint32_t at, uint32_t value)
{
    uint8_t *const sfr = s->sfr;
    value &= 0xFF;
    if (at < 0x80) {
        s->iram[at] = (uint8_t)value;
    } else if (at == ACC) {
        sfr[ACC - 0x80] = (uint8_t)value;
        sfr[PSW - 0x80] = (uint8_t)((sfr[PSW - 0x80] & 0xFE) | parity(value));
    } else if (at == PSW) {
        sfr[PSW - 0x80] = (uint8_t)((value & 0xFE) | parity(sfr[ACC - 0x80]));
    } else {
        sfr[at - 0x80] = (uint8_t)value;
    }
}

static inline uint32_t indirect(const Mcs *s, uint32_t at)
{
    return at < s->iram_size ? s->iram[at] : 0xFF;
}

static inline void write_indirect(Mcs *s, uint32_t at, uint32_t value)
{
    if (at < s->iram_size)
        s->iram[at] = (uint8_t)value;
}

static inline void push_byte(Mcs *s, uint32_t value)
{
    uint32_t sp = (s->sfr[SP - 0x80] + 1u) & 0xFF;
    s->sfr[SP - 0x80] = (uint8_t)sp;
    write_indirect(s, sp, value);
}

static inline uint32_t pop_byte(Mcs *s)
{
    uint32_t sp = s->sfr[SP - 0x80];
    s->sfr[SP - 0x80] = (uint8_t)(sp - 1);
    return indirect(s, sp);
}

/* Runs until s->limit. An instruction that Python has to do has had no effect when this returns. */
PV_API int pv_mcs51_run(Mcs *s)
{
    const uint8_t *const rom = s->rom;
    const uint8_t *const marks = s->marks;
    uint8_t *const iram = s->iram;
    uint8_t *const sfr = s->sfr;
    int64_t cycles = s->cycles;
    const int64_t limit = s->limit;
    uint32_t pc = s->pc;
    int why = PV_LIMIT;

#define A sfr[ACC - 0x80]
#define PSWR sfr[PSW - 0x80]
#define BYTE(n) rom[(pc + (n)) & 0xFFFF]
#define NEXT(length, cost) do { pc = (pc + (length)) & 0xFFFF; cycles += (cost); } while (0)
/* the relative branch in the last byte of an instruction of `length` bytes */
#define BRANCH(length, taken, cost) do { \
        uint32_t rel_ = BYTE((length) - 1); \
        pc = (pc + (length) + ((taken) ? rel_ - (rel_ & 0x80 ? 0x100u : 0u) : 0u)) & 0xFFFF; \
        cycles += (cost); \
    } while (0)
#define BAIL do { why = PV_BAIL; goto out; } while (0)
#define SET_A(v) do { uint32_t a_ = (v) & 0xFF; A = (uint8_t)a_; PSWR = (uint8_t)((PSWR & 0xFE) | parity(a_)); } while (0)
#define CARRY(set) do { PSWR = (uint8_t)((set) ? PSWR | CY : PSWR & 0x7F); } while (0)
#define NEEDS_READ(at, latch) do { if (!readable(s, (at), (latch), cycles)) BAIL; } while (0)
#define NEEDS_WRITE(at, v) do { if (!writable(s, (at), (v) & 0xFF)) BAIL; } while (0)
#define BIT_BYTE(bit) ((bit) < 0x80 ? 0x20u + ((bit) >> 3) : (bit) & 0xF8u)

    while (cycles < limit) {
        uint32_t op, col, row, bank, reg, at, value, other, bit, length, mask, result;
        const uint32_t start = pc;

        if (marks && marks[pc >> 3] >> (pc & 7) & 1 && (int64_t)pc != s->skip)
            { why = PV_BREAK; goto out; }
        op = rom[pc];
        col = op & 15;
        row = op >> 4;
        bank = PSWR & 0x18;

        if (col >= 4) {
            /* the operand: 4 differs per row, 5 direct, 6-7 @Ri, 8-F Rn */
            reg = col >= 8 ? bank + col - 8 : col >= 6 ? iram[bank + col - 6] : 0;
            switch (row) {
            case 0:
            case 1: {
                uint32_t delta = row ? 0xFF : 1;
                if (col == 4) {
                    SET_A(A + delta);
                    NEXT(1, 1);
                } else if (col == 5) {
                    at = BYTE(1);
                    NEEDS_READ(at, 1);
                    value = (read_at(s, at, 1) + delta) & 0xFF;
                    NEEDS_WRITE(at, value);
                    write_at(s, at, value);
                    NEXT(2, 1);
                } else if (col < 8) {
                    write_indirect(s, reg, indirect(s, reg) + delta);
                    NEXT(1, 1);
                } else {
                    iram[reg] = (uint8_t)(iram[reg] + delta);
                    NEXT(1, 1);
                }
                break;
            }
            case 2: case 3: case 4: case 5: case 6: case 9: case 14:
                if (col == 4) {
                    if (row == 14) {            /* CLR A */
                        SET_A(0);
                        NEXT(1, 1);
                        break;
                    }
                    value = BYTE(1);
                    length = 2;
                } else if (col == 5) {
                    at = BYTE(1);
                    NEEDS_READ(at, 0);
                    value = read_at(s, at, 0);
                    length = 2;
                } else {
                    value = col < 8 ? indirect(s, reg) : iram[reg];
                    length = 1;
                }
                if (row == 2 || row == 3) {
                    uint32_t a = A, carry = row == 3 ? PSWR >> 7 : 0, total = a + value + carry, r = total & 0xFF;
                    uint32_t flags = (total > 255 ? CY : 0) | ((a & 15) + (value & 15) + carry > 15 ? AC : 0)
                                     | (~(a ^ value) & (a ^ r) & 0x80 ? OV : 0);
                    PSWR = (uint8_t)((PSWR & 0x3B) | flags);
                    SET_A(r);
                } else if (row == 9) {
                    uint32_t a = A, carry = PSWR >> 7, r = (a - value - carry) & 0xFF;
                    uint32_t flags = (a < value + carry ? CY : 0) | ((a & 15) < (value & 15) + carry ? AC : 0)
                                     | ((a ^ value) & (a ^ r) & 0x80 ? OV : 0);
                    PSWR = (uint8_t)((PSWR & 0x3B) | flags);
                    SET_A(r);
                } else {
                    SET_A(row == 4 ? A | value : row == 5 ? (A & value) : row == 6 ? A ^ value : value);
                }
                NEXT(length, 1);
                break;
            case 7:                             /* MOV x,#data */
                if (col == 4) {
                    SET_A(BYTE(1));
                    NEXT(2, 1);
                } else if (col == 5) {
                    at = BYTE(1);
                    value = BYTE(2);
                    NEEDS_WRITE(at, value);
                    write_at(s, at, value);
                    NEXT(3, 2);
                } else {
                    if (col < 8)
                        write_indirect(s, reg, BYTE(1));
                    else
                        iram[reg] = BYTE(1);
                    NEXT(2, 1);
                }
                break;
            case 8:
                if (col == 4) {                 /* DIV AB */
                    uint32_t a = A, b = sfr[BREG - 0x80];
                    PSWR = (uint8_t)((PSWR & 0x7B) | (b ? 0 : OV));
                    if (b) {
                        sfr[BREG - 0x80] = (uint8_t)(a % b);
                        SET_A(a / b);
                    }
                    NEXT(1, 4);
                } else if (col == 5) {          /* MOV direct,direct: the source comes first */
                    uint32_t from = BYTE(1);
                    at = BYTE(2);
                    NEEDS_READ(from, 0);
                    value = read_at(s, from, 0);
                    NEEDS_WRITE(at, value);
                    write_at(s, at, value);
                    NEXT(3, 2);
                } else {                        /* MOV direct,x */
                    at = BYTE(1);
                    value = col < 8 ? indirect(s, reg) : iram[reg];
                    NEEDS_WRITE(at, value);
                    write_at(s, at, value);
                    NEXT(2, 2);
                }
                break;
            case 10:
                if (col == 4) {                 /* MUL AB */
                    uint32_t product = (uint32_t)A * sfr[BREG - 0x80];
                    PSWR = (uint8_t)((PSWR & 0x7B) | (product > 255 ? OV : 0));
                    sfr[BREG - 0x80] = (uint8_t)(product >> 8);
                    SET_A(product);
                    NEXT(1, 4);
                } else if (col == 5) {
                    BAIL;                       /* the reserved operation code */
                } else {                        /* MOV x,direct */
                    at = BYTE(1);
                    NEEDS_READ(at, 0);
                    value = read_at(s, at, 0);
                    if (col < 8)
                        write_indirect(s, reg, value);
                    else
                        iram[reg] = (uint8_t)value;
                    NEXT(2, 2);
                }
                break;
            case 11:                            /* CJNE */
                if (col == 4) {
                    value = A;
                    other = BYTE(1);
                } else if (col == 5) {
                    at = BYTE(1);
                    NEEDS_READ(at, 0);
                    value = A;
                    other = read_at(s, at, 0);
                } else {
                    value = col < 8 ? indirect(s, reg) : iram[reg];
                    other = BYTE(1);
                }
                CARRY(value < other);
                BRANCH(3, value != other, 2);
                break;
            case 12:
                if (col == 4) {                 /* SWAP A */
                    SET_A(A >> 4 | A << 4);
                    NEXT(1, 1);
                } else if (col == 5) {          /* XCH A,direct */
                    at = BYTE(1);
                    NEEDS_READ(at, 0);
                    value = read_at(s, at, 0);
                    other = A;
                    NEEDS_WRITE(at, other);
                    write_at(s, at, other);
                    SET_A(value);
                    NEXT(2, 1);
                } else {
                    value = indirect(s, reg);       /* @Ri, or the address of Rn */
                    write_indirect(s, reg, A);
                    SET_A(value);
                    NEXT(1, 1);
                }
                break;
            case 13:
                if (col == 4) {                 /* DA A */
                    uint32_t a = A, psw = PSWR, carry = psw & CY;
                    if ((a & 15) > 9 || psw & AC) {
                        a += 6;
                        carry |= a >> 8;
                        a &= 0xFF;
                    }
                    if (a > 0x9F || carry) {
                        a += 0x60;
                        carry |= a >> 8;
                    }
                    if (carry)                  /* it can set the carry, it never clears it */
                        PSWR |= CY;
                    SET_A(a);
                    NEXT(1, 1);
                } else if (col == 5) {          /* DJNZ direct */
                    at = BYTE(1);
                    NEEDS_READ(at, 1);
                    value = (read_at(s, at, 1) - 1) & 0xFF;
                    NEEDS_WRITE(at, value);
                    write_at(s, at, value);
                    BRANCH(3, value, 2);
                } else if (col < 8) {           /* XCHD */
                    value = indirect(s, reg);
                    other = A;
                    write_indirect(s, reg, (value & 0xF0) | (other & 15));
                    SET_A((other & 0xF0) | (value & 15));
                    NEXT(1, 1);
                } else {                        /* DJNZ Rn */
                    int64_t skipped = 0;
                    value = (iram[reg] - 1u) & 0xFF;
                    iram[reg] = (uint8_t)value;
                    if (value && BYTE(1) == 0xFE) {     /* a delay loop: in one go, up to the next event */
                        skipped = (limit - cycles) / 2 - 1;
                        if (skipped > (int64_t)value - 1)
                            skipped = (int64_t)value - 1;
                        if (skipped > 0)
                            iram[reg] = (uint8_t)(value - (uint32_t)skipped);
                        else
                            skipped = 0;
                    }
                    BRANCH(2, value, 2 + 2 * skipped);
                }
                break;
            default:                            /* 15: MOV x,A and CPL A */
                if (col == 4) {
                    SET_A(A ^ 0xFF);
                    NEXT(1, 1);
                } else if (col == 5) {
                    at = BYTE(1);
                    NEEDS_WRITE(at, A);
                    write_at(s, at, A);
                    NEXT(2, 1);
                } else {
                    if (col < 8)
                        write_indirect(s, reg, A);
                    else
                        iram[reg] = A;
                    NEXT(1, 1);
                }
                break;
            }
        } else if (col == 1) {                  /* AJMP, ACALL */
            uint32_t after = (pc + 2) & 0xFFFF, target = (after & 0xF800) | (op >> 5) << 8 | BYTE(1);
            if (op & 0x10) {
                push_byte(s, after & 0xFF);
                push_byte(s, after >> 8);
            }
            pc = target;
            cycles += 2;
        } else if (col == 0) {
            switch (row) {
            case 0: NEXT(1, 1); break;
            case 1: case 2: case 3:             /* JBC, JB, JNB */
                bit = BYTE(1);
                at = BIT_BYTE(bit);
                mask = 1u << (bit & 7);
                NEEDS_READ(at, row == 1);
                value = read_at(s, at, row == 1) & mask;
                if (row == 1 && value) {
                    result = read_at(s, at, 1) & ~mask;
                    NEEDS_WRITE(at, result);
                    write_at(s, at, result);
                }
                BRANCH(3, row == 3 ? !value : value != 0, 2);
                break;
            case 4: BRANCH(2, PSWR & CY, 2); break;
            case 5: BRANCH(2, !(PSWR & CY), 2); break;
            case 6: BRANCH(2, !A, 2); break;
            case 7: BRANCH(2, A, 2); break;
            case 8:                             /* SJMP */
                if (BYTE(1) == 0xFE) {          /* to itself: only an interrupt ends it */
                    int64_t half = (limit - cycles + 1) / 2;
                    cycles += 2 * (half > 1 ? half : 1);
                } else {
                    BRANCH(2, 1, 2);
                }
                break;
            case 9:                             /* MOV DPTR,#data16 */
                sfr[DPH - 0x80] = BYTE(1);
                sfr[DPL - 0x80] = BYTE(2);
                NEXT(3, 2);
                break;
            case 10: case 11:                   /* ORL C,/bit and ANL C,/bit */
                bit = BYTE(1);
                at = BIT_BYTE(bit);
                NEEDS_READ(at, 0);
                value = read_at(s, at, 0) >> (bit & 7) & 1;
                CARRY(row == 10 ? (PSWR >> 7) | !value : (PSWR >> 7) & !value);
                NEXT(2, 2);
                break;
            case 12:                            /* PUSH */
                at = BYTE(1);
                NEEDS_READ(at, 0);
                push_byte(s, read_at(s, at, 0));
                NEXT(2, 2);
                break;
            case 13: {                          /* POP: SP itself may be the target */
                uint32_t sp = sfr[SP - 0x80];
                at = BYTE(1);
                value = indirect(s, sp);
                NEEDS_WRITE(at, value);
                sfr[SP - 0x80] = (uint8_t)(sp - 1);
                write_at(s, at, value);
                NEXT(2, 2);
                break;
            }
            case 14:
                if (!s->xram_there)
                    BAIL;
                SET_A(s->xram[(uint32_t)sfr[DPH - 0x80] << 8 | sfr[DPL - 0x80]]);
                NEXT(1, 2);
                break;
            default:
                if (!s->xram_there)
                    BAIL;
                s->xram[(uint32_t)sfr[DPH - 0x80] << 8 | sfr[DPL - 0x80]] = A;
                NEXT(1, 2);
                break;
            }
        } else if (col == 2) {
            switch (row) {
            case 0: pc = (uint32_t)BYTE(1) << 8 | BYTE(2); cycles += 2; break;
            case 1: {
                uint32_t after = (pc + 3) & 0xFFFF, target = (uint32_t)BYTE(1) << 8 | BYTE(2);
                push_byte(s, after & 0xFF);
                push_byte(s, after >> 8);
                pc = target;
                cycles += 2;
                break;
            }
            case 2: case 3:
                value = pop_byte(s);
                pc = value << 8;
                pc |= pop_byte(s);
                cycles += 2;
                if (row == 3) {                 /* RETI */
                    if (s->skip == (int64_t)start)
                        s->skip = -1;
                    why = PV_RETI;
                    goto out;
                }
                break;
            case 4: case 5: case 6:             /* ORL, ANL, XRL direct,A */
                at = BYTE(1);
                NEEDS_READ(at, 1);
                value = read_at(s, at, 1);
                value = row == 4 ? value | A : row == 5 ? value & A : value ^ A;
                NEEDS_WRITE(at, value);
                write_at(s, at, value);
                NEXT(2, 1);
                break;
            case 7: case 8: case 10:            /* ORL C,bit, ANL C,bit, MOV C,bit */
                bit = BYTE(1);
                at = BIT_BYTE(bit);
                NEEDS_READ(at, 0);
                value = read_at(s, at, 0) >> (bit & 7) & 1;
                CARRY(row == 7 ? (PSWR >> 7) | value : row == 8 ? (PSWR >> 7) & value : value);
                NEXT(2, row == 10 ? 1 : 2);
                break;
            case 9: case 11: case 12: case 13:  /* MOV bit,C, CPL bit, CLR bit, SETB bit */
                bit = BYTE(1);
                at = BIT_BYTE(bit);
                mask = 1u << (bit & 7);
                NEEDS_READ(at, 1);
                value = read_at(s, at, 1);
                result = row == 9 ? (PSWR & CY ? value | mask : value & ~mask)
                         : row == 11 ? value ^ mask : row == 12 ? value & ~mask : value | mask;
                NEEDS_WRITE(at, result);
                write_at(s, at, result);
                NEXT(2, row == 9 ? 2 : 1);
                break;
            default:                            /* MOVX with @R0 */
                if (!s->xram_there)
                    BAIL;
                at = (uint32_t)sfr[P2 - 0x80] << 8 | iram[bank];
                if (row == 14)
                    SET_A(s->xram[at]);
                else
                    s->xram[at] = A;
                NEXT(1, 2);
                break;
            }
        } else {                                /* col 3 */
            switch (row) {
            case 0: SET_A(A >> 1 | A << 7); NEXT(1, 1); break;
            case 1:
                value = A;
                result = value >> 1 | (PSWR >> 7) << 7;
                CARRY(value & 1);
                SET_A(result);
                NEXT(1, 1);
                break;
            case 2: SET_A(A << 1 | A >> 7); NEXT(1, 1); break;
            case 3:
                value = A;
                result = value << 1 | PSWR >> 7;
                CARRY(value >> 7);
                SET_A(result);
                NEXT(1, 1);
                break;
            case 4: case 5: case 6:             /* ORL, ANL, XRL direct,#data */
                at = BYTE(1);
                NEEDS_READ(at, 1);
                value = read_at(s, at, 1);
                value = row == 4 ? value | BYTE(2) : row == 5 ? value & BYTE(2) : value ^ BYTE(2);
                NEEDS_WRITE(at, value);
                write_at(s, at, value);
                NEXT(3, 2);
                break;
            case 7:                             /* JMP @A+DPTR */
                pc = (((uint32_t)sfr[DPH - 0x80] << 8 | sfr[DPL - 0x80]) + A) & 0xFFFF;
                cycles += 2;
                break;
            case 8: SET_A(rom[(pc + 1 + A) & 0xFFFF]); NEXT(1, 2); break;
            case 9: SET_A(rom[(((uint32_t)sfr[DPH - 0x80] << 8 | sfr[DPL - 0x80]) + A) & 0xFFFF]); NEXT(1, 2); break;
            case 10: {                          /* INC DPTR */
                uint32_t dptr = ((uint32_t)sfr[DPH - 0x80] << 8 | sfr[DPL - 0x80]) + 1;
                sfr[DPH - 0x80] = (uint8_t)(dptr >> 8);
                sfr[DPL - 0x80] = (uint8_t)dptr;
                NEXT(1, 2);
                break;
            }
            case 11: CARRY(!(PSWR & CY)); NEXT(1, 1); break;
            case 12: CARRY(0); NEXT(1, 1); break;
            case 13: CARRY(1); NEXT(1, 1); break;
            default:                            /* MOVX with @R1 */
                if (!s->xram_there)
                    BAIL;
                at = (uint32_t)sfr[P2 - 0x80] << 8 | iram[bank + 1];
                if (row == 14)
                    SET_A(s->xram[at]);
                else
                    s->xram[at] = A;
                NEXT(1, 2);
                break;
            }
        }
        if (s->skip == (int64_t)start)      /* the instruction with the breakpoint has run */
            s->skip = -1;
    }
out:
    s->cycles = cycles;
    s->pc = pc;
    return why;
#undef A
}
