/* Instructions of the AVR controllers, see docs/NATIVE_CORE.md. GPL-3.0-or-later.
 *
 * The reference is AvrCore in avr_core.py. This file runs what touches only registers, SRAM and flash.
 * Accesses to peripheral registers go to Python one by one (PV_LOAD, PV_STORE), rare instructions as a whole
 * (PV_BAIL). There is no second decoder: Python fills in the entry of an instruction when it is met first. */
#include "pvcore.h"

/* One name for each entry; pv_avr_operations gives them to Python in this order. */
#define OPERATIONS(X) \
    X(PYTHON) X(NOP) X(ADD) X(ADC) X(SUB) X(SUBI) X(SBC) X(SBCI) X(CP) X(CPI) X(CPC) X(NEG) X(AND) X(ANDI) X(OR) X(ORI) \
    X(EOR) X(COM) X(INC) X(DEC) X(LSR) X(ROR) X(ASR) X(SWAP) X(MOV) X(MOVW) X(LDI) X(ADIW) X(SBIW) X(MUL) X(MULS) \
    X(MULSU) X(FMUL) X(FMULS) X(FMULSU) X(IN) X(OUT) X(LDS) X(STS) X(SBI) X(CBI) X(ONE) X(PAUSE) X(SBIC) X(SBIS) X(SBRC) X(SBRS) \
    X(CPSE) X(LD) X(LDINC) X(LDDEC) X(ST) X(STINC) X(STDEC) X(LPM) X(ELPM) X(PUSH) X(POP) X(RJMP) X(JMP) X(IJMP) \
    X(EIJMP) X(RCALL) X(CALL) X(ICALL) X(EICALL) X(RET) X(RETI) X(BRBS) X(BRBC) X(BSET) X(BCLR) X(BST) X(BLD) X(WDR)

#define NUMBER(name) OP_##name,
#define NAME(name) #name " "
enum { OPERATIONS(NUMBER) OP_COUNT };

enum {
    PV_DECODE = 5,      /* Python has to fill in the entry at the program counter */
    PV_QUEUE = 6        /* the queue of the SPI is full */
};

/* What a register of the I/O space is for a read and for a write. */
enum { TO_PYTHON = 0, MEMORY = 1, STACK_LOW = 2, STACK_HIGH = 3, STATUS = 4, PIN = 5, IGNORED = 6, SAME = 7, SPI_DATA = 8 };

enum { FC = 0x01, FZ = 0x02, FN = 0x04, FV = 0x08, FS = 0x10, FH = 0x20, FT = 0x40, FI = 0x80 };
#define ZNVS (FZ | FN | FV | FS)

#define NOWHERE 0xFFFFFFFFu
#define IO_SPACE 0x200u
#define NEVER ((int64_t)1 << 62)
#define QUEUE 4096u

/* Bytes that the SPI sends to devices that only listen: Python hands them over together before anything else happens. */
typedef struct {
    int64_t done, length;       /* end of the byte on its way or NEVER; cycles of a byte */
    uint32_t armed, incoming, queued, data, status;     /* incoming: what every byte receives; then two addresses */
    uint32_t unused;
    int64_t begin[QUEUE];
    uint8_t bytes[QUEUE];
} Stream;

typedef struct {
    uint8_t op, a, b, words;    /* words 0: not decoded yet */
    uint32_t k;
} Entry;

typedef struct {
    /* in and out, packed by native/avr.py */
    int64_t cycles, limit, wdt_from, now;       /* now: the cycle of an access */
    uint32_t address, value, ready, busy, forget;       /* busy: ports whose PIN register Python reads */
    uint32_t first, jumped, fresh, pc, sreg, sp, irq, returns, raised;
    /* the chip */
    uint32_t word_mask, flash_mask, ram_start, ram_end, stack_mask, big, rampz, eind;
    uint8_t *mem;
    const uint8_t *flash;
    const Entry *entries;
    const uint8_t *marks;       /* one bit for each word with a breakpoint, or NULL */
    uint8_t *seen;              /* a copy of mem */
    const uint8_t *readers, *writers;           /* for each address below IO_SPACE */
    const uint16_t *masks;
    /* a state that repeats itself */
    int64_t seen_cycles;
    uint64_t count, take, changes, seen_changes;
    uint32_t seen_pc, seen_sreg, seen_sp;
    Stream spi;
} Avr;

PV_API size_t pv_avr_size(void)
{
    return sizeof(Avr);
}

PV_API size_t pv_avr_stream_offset(void)
{
    return offsetof(Avr, spi);
}

PV_API size_t pv_avr_entry_size(void)
{
    return sizeof(Entry);
}

PV_API const char *pv_avr_operations(void)
{
    return OPERATIONS(NAME);
}

static inline uint32_t sign_and_zero(uint32_t r, uint32_t overflow)
{
    uint32_t n = r >> 7 & 1;
    return (r ? 0 : FZ) | n << 2 | overflow << 3 | (n ^ overflow) << 4;
}

static inline uint32_t add_flags(uint32_t sreg, uint32_t x, uint32_t y, uint32_t t)
{
    uint32_t r = t & 0xFF;
    return (sreg & (FT | FI)) | t >> 8 | ((x ^ y ^ t) << 1 & FH) | sign_and_zero(r, ((x ^ t) & (y ^ t)) >> 7 & 1);
}

/* x - y - carry; `chained` instructions can only clear Z. */
static inline uint32_t subtract(uint32_t *sreg, uint32_t x, uint32_t y, uint32_t carry, int chained)
{
    uint32_t t = x - y - carry, r = t & 0xFF, old = *sreg;
    uint32_t f = (old & (FT | FI)) | (t >> 8 & 1) | ((x ^ y ^ t) << 1 & FH) | sign_and_zero(r, ((x ^ y) & (x ^ t)) >> 7 & 1);
    if (chained && !(old & FZ))
        f &= ~(uint32_t)FZ;
    *sreg = f;
    return r;
}

static inline int two_words(uint32_t op)
{
    return (op & 0xFE0F) == 0x9000 || (op & 0xFE0F) == 0x9200 || (op & 0xFE0C) == 0x940C;
}

/* Runs until s->limit. An instruction that Python has to help with has had no effect when this returns. */
PV_API int pv_avr_run(Avr *s)
{
    uint8_t *const m = s->mem;
    const uint8_t *const flash = s->flash;
    const uint8_t *const marks = s->marks;
    const uint32_t word_mask = s->word_mask, ram_start = s->ram_start, ram_end = s->ram_end;
    Stream *const spi = &s->spi;
    int64_t cycles = s->cycles, limit = s->limit, stop = spi->armed && spi->done < limit ? spi->done : limit;
    uint32_t pc = s->pc, sreg = s->sreg, sp = s->sp, first = s->first, jumped = s->jumped;
    uint32_t address, value, x, y, t, r, d, ready = s->ready;
    uint64_t changes = s->changes;
    int why = PV_LIMIT;

    s->ready = 0;
    if (s->fresh) {
        s->fresh = 0;
        s->count = 0;
        s->take = 2;
        s->seen_pc = NOWHERE;
    }
    if (s->forget) {
        s->forget = 0;
        s->seen_pc = NOWHERE;
    }

#define STORE(at, byte) do { uint8_t new_ = (uint8_t)(byte); uint8_t *p_ = m + (at); changes += *p_ != new_; *p_ = new_; } while (0)
#define NEXT(c) do { pc = (pc + 1) & word_mask; cycles += (c); jumped = 0; } while (0)
#define NEXT2(c) do { pc = (pc + 2) & word_mask; cycles += (c); jumped = 0; } while (0)
#define JUMP(to, c) do { pc = (to) & word_mask; cycles += (c); jumped = 1; } while (0)
#define LEAVE(reason) do { why = (reason); goto out; } while (0)
#define WORD(at) ((uint32_t)m[at] | (uint32_t)m[(at) + 1] << 8)

/* value = the byte at `address` for an instruction of `cost` cycles */
#define READ(cost) do { \
        if (address >= ram_start) { \
            if (address > ram_end) \
                LEAVE(PV_BAIL); \
            value = m[address]; \
        } else { \
            switch (s->readers[address]) { \
            case MEMORY: value = m[address]; break; \
            case STACK_LOW: value = sp & 0xFF; break; \
            case STACK_HIGH: value = sp >> 8; break; \
            case STATUS: value = sreg; break; \
            case SPI_DATA: \
                if (spi->armed) { \
                    value = m[address]; \
                    m[spi->status] &= 0x3F; \
                    s->seen_pc = NOWHERE; \
                    break; \
                } \
                /* fall through */ \
            default: \
                if (ready) { \
                    ready = 0; \
                    value = s->value & 0xFF; \
                } else if (s->readers[address] == PIN && !(s->busy & s->masks[address])) { \
                    value = m[address]; \
                } else { \
                    s->address = address; \
                    s->now = cycles + (cost) - 1; \
                    LEAVE(PV_LOAD); \
                } \
            } \
        } \
    } while (0)

/* A byte for the SPI; one that is still on its way makes it a collision. */
#define SEND(cost) do { \
        if (spi->done != NEVER) { \
            m[spi->status] |= 0x40; \
        } else { \
            m[spi->status] &= 0x3F; \
            spi->begin[spi->queued] = cycles + (cost); \
            spi->bytes[spi->queued++] = (uint8_t)value; \
            spi->done = cycles + (cost) + spi->length; \
            stop = spi->queued == QUEUE ? cycles : spi->done < limit ? spi->done : limit; \
        } \
        s->seen_pc = NOWHERE; \
    } while (0)

/* the byte at `address` = value */
#define WRITE(cost) do { \
        if (address >= ram_start) { \
            if (address > ram_end) \
                LEAVE(PV_BAIL); \
            STORE(address, value); \
        } else { \
            switch (s->writers[address]) { \
            case MEMORY: m[address] = (uint8_t)value; break; \
            case STACK_LOW: sp = (sp & 0xFF00) | value; break; \
            case STACK_HIGH: sp = (sp & 0xFF) | (value & s->stack_mask) << 8; break; \
            case STATUS: SET_STATUS(value); break; \
            case IGNORED: break; \
            case SPI_DATA: \
                if (spi->armed) { \
                    SEND(cost); \
                    break; \
                } \
                /* fall through */ \
            default: \
                if (ready) { \
                    ready = 0; \
                } else if (s->writers[address] != SAME || (value & s->masks[address]) != m[address]) { \
                    s->address = address; \
                    s->value = value; \
                    s->now = cycles + (cost); \
                    LEAVE(PV_STORE); \
                } \
            } \
        } \
    } while (0)

/* A waiting interrupt begins one instruction after the flag was set. */
#define SET_STATUS(to) do { \
        uint32_t new_ = (to); \
        if ((new_ & ~sreg & FI) && s->irq) { \
            s->raised = 1; \
            limit = stop = cycles; \
        } \
        sreg = new_; \
    } while (0)

#define PUSH(byte) do { if (sp <= ram_end) STORE(sp, byte); sp = (sp - 1) & 0xFFFF; } while (0)
#define ROOM(bytes) do { if (sp < ram_start + (bytes) - 1) LEAVE(PV_BAIL); } while (0)
#define POP(into) do { sp = (sp + 1) & 0xFFFF; (into) = sp <= ram_end ? m[sp] : 0; } while (0)
#define CALL(to, words, c) do { \
        uint32_t back_ = (pc + (words)) & word_mask, to_ = (to); \
        ROOM(s->big ? 3u : 2u); \
        PUSH(back_ & 0xFF); \
        PUSH(back_ >> 8 & 0xFF); \
        if (s->big) \
            PUSH(back_ >> 16); \
        JUMP(to_, (c) + (s->big ? 1 : 0)); \
    } while (0)
#define SKIP(condition) do { \
        if (condition) { \
            uint32_t at_ = 2 * ((pc + 1) & word_mask) & s->flash_mask; \
            uint32_t n_ = two_words(pv_load(flash + at_, 2)) ? 2 : 1; \
            pc = (pc + 1 + n_) & word_mask; \
            cycles += 1 + n_; \
            jumped = 1; \
        } else { \
            NEXT(1); \
        } \
    } while (0)
#define PRODUCT(p, fractional) do { \
        t = (uint32_t)(p) & 0xFFFF; \
        x = t >> 15; \
        if (fractional) \
            t = t << 1 & 0xFFFF; \
        m[0] = (uint8_t)t; \
        m[1] = (uint8_t)(t >> 8); \
        sreg = (sreg & ~(uint32_t)(FZ | FC)) | (t ? 0 : FZ) | x; \
        NEXT(2); \
    } while (0)
#define LOGIC(result) do { \
        r = (result) & 0xFF; \
        m[d] = (uint8_t)r; \
        sreg = (sreg & ~(uint32_t)ZNVS) | sign_and_zero(r, 0); \
        NEXT(1); \
    } while (0)
#define SHIFT(result) do { \
        x = m[d]; \
        r = (result); \
        m[d] = (uint8_t)r; \
        x &= 1; \
        y = r >> 7; \
        sreg = (sreg & ~(uint32_t)(ZNVS | FC)) | x | (r ? 0 : FZ) | y << 2 | (y ^ x) << 3 | x << 4; \
        NEXT(1); \
    } while (0)
#define SIGNED(at) ((int32_t)(int8_t)m[at])

  for (;;) {
    while (cycles < stop) {
        const Entry *e = &s->entries[pc];
        if (!e->words)
            LEAVE(PV_DECODE);
        if (!ready) {
            if (jumped) {
                /* A state that repeats itself without any side effect repeats until the next event. */
                if (pc == s->seen_pc && sreg == s->seen_sreg && sp == s->seen_sp && !memcmp(m, s->seen, ram_start)
                    && (changes == s->seen_changes || !memcmp(m + ram_start, s->seen + ram_start, ram_end + 1 - ram_start))) {
                    int64_t period = cycles - s->seen_cycles;
                    int64_t repeats = period > 0 ? (stop - cycles) / period : 0;
                    if (repeats > 0) {
                        if (s->wdt_from >= s->seen_cycles)
                            s->wdt_from += repeats * period;
                        cycles += repeats * period;
                    }
                    s->seen_pc = NOWHERE;
                    if (cycles >= stop)
                        break;
                }
                if (++s->count == s->take) {
                    s->take *= 2;
                    s->seen_pc = pc;
                    s->seen_sreg = sreg;
                    s->seen_sp = sp;
                    s->seen_cycles = cycles;
                    s->seen_changes = changes;
                    memcpy(s->seen, m, (size_t)ram_end + 1);
                }
            }
            if (marks && !first && marks[pc >> 3] >> (pc & 7) & 1)
                LEAVE(PV_BREAK);
        }
        first = 0;
        d = e->a & 31;
        switch (e->op) {
        case OP_NOP: NEXT(1); break;
        case OP_ADD:
        case OP_ADC:
            x = m[d];
            y = m[e->b & 31];
            t = x + y + (e->op == OP_ADC ? sreg & FC : 0);
            m[d] = (uint8_t)t;
            sreg = add_flags(sreg, x, y, t);
            NEXT(1);
            break;
        case OP_SUB: m[d] = (uint8_t)subtract(&sreg, m[d], m[e->b & 31], 0, 0); NEXT(1); break;
        case OP_SUBI: m[d] = (uint8_t)subtract(&sreg, m[d], e->k, 0, 0); NEXT(1); break;
        case OP_SBC: m[d] = (uint8_t)subtract(&sreg, m[d], m[e->b & 31], sreg & FC, 1); NEXT(1); break;
        case OP_SBCI: m[d] = (uint8_t)subtract(&sreg, m[d], e->k, sreg & FC, 1); NEXT(1); break;
        case OP_CP: subtract(&sreg, m[d], m[e->b & 31], 0, 0); NEXT(1); break;
        case OP_CPI: subtract(&sreg, m[d], e->k, 0, 0); NEXT(1); break;
        case OP_CPC: subtract(&sreg, m[d], m[e->b & 31], sreg & FC, 1); NEXT(1); break;
        case OP_NEG: m[d] = (uint8_t)subtract(&sreg, 0, m[d], 0, 0); NEXT(1); break;
        case OP_AND: LOGIC(m[d] & m[e->b & 31]); break;
        case OP_ANDI: LOGIC(m[d] & e->k); break;
        case OP_OR: LOGIC(m[d] | m[e->b & 31]); break;
        case OP_ORI: LOGIC(m[d] | e->k); break;
        case OP_EOR: LOGIC(m[d] ^ m[e->b & 31]); break;
        case OP_COM: sreg |= FC; LOGIC(0xFFu - m[d]); break;
        case OP_INC:
            r = (m[d] + 1u) & 0xFF;
            m[d] = (uint8_t)r;
            sreg = (sreg & ~(uint32_t)ZNVS) | sign_and_zero(r, r == 0x80);
            NEXT(1);
            break;
        case OP_DEC:
            r = (m[d] - 1u) & 0xFF;
            m[d] = (uint8_t)r;
            sreg = (sreg & ~(uint32_t)ZNVS) | sign_and_zero(r, r == 0x7F);
            NEXT(1);
            break;
        case OP_LSR: SHIFT(x >> 1); break;
        case OP_ROR: SHIFT(x >> 1 | (sreg & FC) << 7); break;
        case OP_ASR: SHIFT(x >> 1 | (x & 0x80)); break;
        case OP_SWAP: m[d] = (uint8_t)(m[d] << 4 | m[d] >> 4); NEXT(1); break;
        case OP_MOV: m[d] = m[e->b & 31]; NEXT(1); break;
        case OP_MOVW:
            m[d & 30] = m[e->b & 30];
            m[(d & 30) + 1] = m[(e->b & 30) + 1];
            NEXT(1);
            break;
        case OP_LDI: m[d] = (uint8_t)e->k; NEXT(1); break;
        case OP_ADIW:
        case OP_SBIW:
            d &= 30;
            x = WORD(d);
            t = e->op == OP_ADIW ? x + e->k : x - e->k;
            y = (e->op == OP_ADIW ? ~x & t : x & ~t) >> 15 & 1;
            r = t & 0xFFFF;
            m[d] = (uint8_t)r;
            m[d + 1] = (uint8_t)(r >> 8);
            sreg = (sreg & (FH | FT | FI)) | (t >> 16 & 1) | (r ? 0 : FZ) | r >> 15 << 2 | y << 3 | (r >> 15 ^ y) << 4;
            NEXT(2);
            break;
        case OP_MUL: PRODUCT(m[d] * (uint32_t)m[e->b & 31], 0); break;
        case OP_MULS: PRODUCT(SIGNED(d) * SIGNED(e->b & 31), 0); break;
        case OP_MULSU: PRODUCT(SIGNED(d) * (int32_t)m[e->b & 31], 0); break;
        case OP_FMUL: PRODUCT(m[d] * (uint32_t)m[e->b & 31], 1); break;
        case OP_FMULS: PRODUCT(SIGNED(d) * SIGNED(e->b & 31), 1); break;
        case OP_FMULSU: PRODUCT(SIGNED(d) * (int32_t)m[e->b & 31], 1); break;
        case OP_IN: address = e->k & 0xFF; READ(1); m[d] = (uint8_t)value; NEXT(1); break;
        case OP_OUT: address = e->k & 0xFF; value = m[d]; WRITE(1); NEXT(1); break;
        case OP_LDS: address = e->k; READ(2); m[d] = (uint8_t)value; NEXT2(2); break;
        case OP_STS: address = e->k; value = m[d]; WRITE(2); NEXT2(2); break;
        case OP_SBI:
        case OP_CBI:
            /* Python gives only registers here that are read like memory. */
            address = e->k & 0xFF;
            value = e->op == OP_SBI ? m[address] | 1u << (e->b & 7) : m[address] & ~(1u << (e->b & 7));
            WRITE(2);
            NEXT(2);
            break;
        case OP_ONE:            /* SBI on flags and PINx: only this bit is written */
            address = e->k & 0xFF;
            value = 1u << (e->b & 7);
            WRITE(2);
            NEXT(2);
            break;
        case OP_PAUSE: NEXT(2); break;      /* CBI there */
        case OP_SBIC: address = e->k & 0xFF; READ(1); SKIP(!(value >> (e->b & 7) & 1)); break;
        case OP_SBIS: address = e->k & 0xFF; READ(1); SKIP(value >> (e->b & 7) & 1); break;
        case OP_SBRC: SKIP(!(m[d] >> (e->b & 7) & 1)); break;
        case OP_SBRS: SKIP(m[d] >> (e->b & 7) & 1); break;
        case OP_CPSE: SKIP(m[d] == m[e->b & 31]); break;
        case OP_LD:
            address = (WORD(e->b & 30) + e->k) & 0xFFFF;
            READ(2);
            m[d] = (uint8_t)value;
            NEXT(2);
            break;
        case OP_LDINC:
        case OP_LDDEC:
            t = WORD(e->b & 30);
            address = e->op == OP_LDINC ? t : (t - 1) & 0xFFFF;
            READ(2);
            t += e->op == OP_LDINC ? 1u : 0xFFFFu;
            m[e->b & 30] = (uint8_t)t;
            m[(e->b & 30) + 1] = (uint8_t)(t >> 8);
            m[d] = (uint8_t)value;
            NEXT(2);
            break;
        case OP_ST:
            address = (WORD(e->b & 30) + e->k) & 0xFFFF;
            value = m[d];
            WRITE(2);
            NEXT(2);
            break;
        case OP_STINC:
        case OP_STDEC:
            t = WORD(e->b & 30);
            address = e->op == OP_STINC ? t : (t - 1) & 0xFFFF;
            value = m[d];
            WRITE(2);
            t += e->op == OP_STINC ? 1u : 0xFFFFu;
            m[e->b & 30] = (uint8_t)t;
            m[(e->b & 30) + 1] = (uint8_t)(t >> 8);
            NEXT(2);
            break;
        case OP_LPM:
            t = WORD(30);
            value = flash[t & s->flash_mask];
            t += e->k;
            m[30] = (uint8_t)t;
            m[31] = (uint8_t)(t >> 8);
            m[d] = (uint8_t)value;
            NEXT(3);
            break;
        case OP_ELPM:
            t = (uint32_t)m[s->rampz] << 16 | WORD(30);
            if ((t + e->k) >> 16 != m[s->rampz])
                LEAVE(PV_BAIL);
            value = flash[t & s->flash_mask];
            t += e->k;
            m[30] = (uint8_t)t;
            m[31] = (uint8_t)(t >> 8);
            m[d] = (uint8_t)value;
            NEXT(3);
            break;
        case OP_PUSH: ROOM(1u); PUSH(m[d]); NEXT(2); break;
        case OP_POP: POP(value); m[d] = (uint8_t)value; NEXT(2); break;
        case OP_RJMP: JUMP(e->k, 2); break;
        case OP_JMP: JUMP(e->k, 3); break;
        case OP_IJMP: JUMP(WORD(30), 2); break;
        case OP_EIJMP: JUMP((uint32_t)m[s->eind] << 16 | WORD(30), 2); break;
        case OP_RCALL: CALL(e->k, 1, 3); break;
        case OP_CALL: CALL(e->k, 2, 4); break;
        case OP_ICALL: CALL(WORD(30), 1, 3); break;
        case OP_EICALL: CALL((uint32_t)m[s->eind] << 16 | WORD(30), 1, 3); break;
        case OP_RET:
        case OP_RETI:
            t = 0;
            if (s->big) {
                POP(value);
                t = value;
            }
            POP(value);
            t = t << 8 | value;
            POP(value);
            t = t << 8 | value;
            JUMP(t, s->big ? 5 : 4);
            if (e->op == OP_RETI) {
                s->returns++;
                SET_STATUS(sreg | FI);
            }
            break;
        case OP_BRBS:
        case OP_BRBC:
            if ((sreg >> (e->b & 7) & 1) == (e->op == OP_BRBS))
                JUMP(e->k, 2);
            else
                NEXT(1);
            break;
        case OP_BSET: SET_STATUS(sreg | 1u << (e->b & 7)); NEXT(1); break;
        case OP_BCLR: SET_STATUS(sreg & ~(1u << (e->b & 7))); NEXT(1); break;
        case OP_BST: sreg = (sreg & ~(uint32_t)FT) | (m[d] >> (e->b & 7) & 1u) << 6; NEXT(1); break;
        case OP_BLD: m[d] = (uint8_t)((m[d] & ~(1u << (e->b & 7))) | (sreg >> 6 & 1) << (e->b & 7)); NEXT(1); break;
        case OP_WDR: NEXT(1); s->wdt_from = cycles; break;
        default: LEAVE(PV_BAIL);
        }
    }
    if (spi->armed && cycles >= spi->done) {
        spi->done = NEVER;
        m[spi->data] = (uint8_t)spi->incoming;
        m[spi->status] |= 0x80;
        s->seen_pc = NOWHERE;
    }
    stop = spi->armed && spi->done < limit ? spi->done : limit;
    if (spi->queued == QUEUE)
        LEAVE(PV_QUEUE);
    if (cycles >= limit)
        break;
  }
out:
    s->cycles = cycles;
    s->pc = pc;
    s->sreg = sreg;
    s->sp = sp;
    s->first = first;
    s->jumped = jumped;
    s->changes = changes;
    return why;
}
