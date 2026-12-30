/* Cortex-M4 (ARMv7E-M, FPv4-SP): the accelerator of `arm_cortex_m.py`. GPL-3.0-or-later.
 *
 * Written from the ARMv7-M Architecture Reference Manual (DDI 0403). It does what `thumb_decode.py` and
 * `thumb_fpu.py` do, with the same results and cycles, and leaves to them: peripherals, faults, everything
 * that changes what decides about exceptions (CPS, MSR, SVC, WFI, exception returns), bit banding,
 * unpredictable forms and whatever is rare. Leaving an instruction to Python is always right.
 *
 * Build with -ffp-contract=off and without fast-math: the FPU emulation depends on IEEE rounding. */
#include <math.h>
#include "pvcore.h"

#define FLASH 0x08000000u
#define SRAM 0x20000000u
#define CCM 0x10000000u
#define RETURNS 0xFFFFFFE0u
#define RESET_CONTROL 0xE000ED0Cu
#define TAKE_LIMIT 4096u
#define SIGN 0x80000000u
#define INFINITY_BITS 0x7F800000u
#define QUIET 0x00400000u
#define DEFAULT_NAN 0x7FC00000u
#define IOC 1u
#define DZC 2u
#define OFC 4u

typedef struct {
    uint8_t op, rd, rn, rm, ra, s, size, cost;
    int32_t imm;
} pv_insn;

typedef struct {
    /* Python writes these before and reads them after every run. */
    uint32_t r[16];
    uint32_t n, z, c, v, q, ge, it, control, fpscr, fpccr, fpu_on;
    uint32_t fresh;                 /* forget what was seen: something else has changed the state */
    int64_t cycles, limit, monitor, skip;
    /* Python sets these when it makes the block. */
    uint8_t *flash, *sram, *ccm;
    uint32_t *s;                    /* 32 single registers */
    pv_insn *cache;                 /* one entry per half word of the start of the flash */
    uint8_t *marks;                 /* one bit per half word of the flash: stop here. Or NULL */
    uint64_t flash_len, sram_len, ccm_len, cache_len;
    uint64_t m3;                    /* a Cortex-M3: no FPU and no DSP extension */
    /* A load or store outside of memory: Python performs the access, the next run finishes the instruction. */
    uint32_t ready, address, size_of_access, value, next;
    /* Private: the search for loops that repeat without changing anything. */
    uint64_t changes, mark_changes;
    int64_t mark_cycle;
    uint32_t mark_pc, take, count;
    uint32_t snapshot[20];
    uint32_t snapshot_s[32];
} pv_arm;

enum {
    OP_UNKNOWN = 0,                 /* not decoded yet: an empty cache */
    OP_PYTHON,
    OP_DP_IMM, OP_DP_REG, OP_SHIFT_REG, OP_MUL16,
    OP_B, OP_BCOND, OP_CBZ, OP_BL, OP_BX, OP_TB,
    OP_LDR, OP_STR, OP_LDM, OP_STM, OP_LDRD, OP_STRD, OP_LDREX, OP_STREX, OP_CLREX,
    OP_ADR, OP_ADD_SP, OP_EXTEND, OP_REV, OP_CLZ, OP_IT, OP_NOP,
    OP_PKH, OP_ADD_WIDE, OP_MOVW, OP_MOVT, OP_SAT, OP_BFX, OP_BFI,
    OP_MLA, OP_SMMUL, OP_DIV, OP_MULL,
    /* DSP */
    OP_PARALLEL, OP_QADD, OP_SEL, OP_XT16, OP_SAT16, OP_SMULXY, OP_SMULWY, OP_SMUAD, OP_SMMLS, OP_USAD8,
    OP_SMLALXY, OP_SMLALD,
    /* floating point; everything from here on needs the unit */
    OP_FIRST_FPU,
    OP_VMOV_TO_S = OP_FIRST_FPU, OP_VMOV_FROM_S, OP_VMSR, OP_VMRS, OP_VBIN, OP_VMLA, OP_VFMA, OP_VIMM, OP_VUNARY,
    OP_VITOF, OP_VFTOI, OP_VCMP, OP_VTWO, OP_VLDR, OP_VSTR, OP_VLDM, OP_VSTM
};

/* kinds of the second operand and of the data processing operations */
enum { AND, BIC, ORR, ORN, EOR, MOV, MVN, ADD, ADC, SBC, SUB, RSB, TST, TEQ, CMN, CMP };
enum { LSL, LSR, ASR, ROR, RRX };
enum { AT_IMM, AT_REG, AT_LITERAL, AT_PRE, AT_POST };

static inline int32_t sext(uint32_t value, unsigned bits)
{
    uint32_t sign = 1u << (bits - 1);
    value &= sign | (sign - 1);
    return (int32_t)((value ^ sign) - sign);
}

/* ------------------------------------------------------------------------------------------ decoder */

static unsigned count_bits(uint32_t mask)
{
    unsigned n = 0;
    for (; mask; mask &= mask - 1)
        n++;
    return n;
}

static void dp(pv_insn *i, int op, unsigned rd, unsigned rn, unsigned s)
{
    i->op = OP_DP_IMM;
    i->ra = 0;
    i->rm = (uint8_t)op;            /* immediate forms keep the operation here */
    i->rd = (uint8_t)rd;
    i->rn = (uint8_t)rn;
    i->s = (uint8_t)s;
}

/* `s`: 0 no flags, 1 flags outside of IT blocks, 2 flags. */
static void dp_imm(pv_insn *i, int op, unsigned rd, unsigned rn, unsigned s, uint32_t value, int carry)
{
    dp(i, op, rd, rn, s);
    i->imm = (int32_t)value;
    i->ra = (uint8_t)carry;         /* 1: the carry is bit 31 of the value */
}

static void dp_reg(pv_insn *i, int op, unsigned rd, unsigned rn, unsigned s, unsigned rm, int kind, unsigned amount)
{
    dp(i, op, rd, rn, s);
    i->op = OP_DP_REG;
    i->rm = (uint8_t)rm;
    i->ra = (uint8_t)(op | kind << 4);
    i->imm = (int32_t)amount;
}

static void memory(pv_insn *i, int load, unsigned rt, unsigned rn, int mode, int32_t imm, unsigned size, int sign)
{
    i->op = load ? OP_LDR : OP_STR;
    i->rd = (uint8_t)rt;
    i->rn = (uint8_t)rn;
    i->ra = (uint8_t)mode;
    i->imm = imm;
    i->s = (uint8_t)(size | (sign ? 8 : 0));
}

static void multiple(pv_insn *i, int load, unsigned rn, uint32_t mask, int down, int writeback)
{
    unsigned n = count_bits(mask);
    if (!mask || rn == 15 || (!load && (mask & 0x8000)))
        return;
    i->op = load ? OP_LDM : OP_STM;
    i->rn = (uint8_t)rn;
    i->imm = (int32_t)mask;
    i->ra = (uint8_t)down;
    i->s = (uint8_t)writeback;
    i->cost = (uint8_t)(1 + n);
}

static void decode16(uint32_t hw, pv_insn *i)
{
    unsigned top = hw >> 11, rd = hw & 7, rn = hw >> 3 & 7, rm = hw >> 6 & 7;

    i->size = 2;
    i->cost = 1;
    if (top <= 2) {                                     /* shift by immediate */
        unsigned amount = hw >> 6 & 31;
        dp_reg(i, MOV, rd, 0, 1, rn, (int)top, amount ? amount : top ? 32 : 0);
    } else if (top == 3) {                              /* add, subtract */
        int op = hw >> 9 & 1 ? SUB : ADD;
        if (hw >> 10 & 1)
            dp_imm(i, op, rd, rn, 1, rm, 0);
        else
            dp_reg(i, op, rd, rn, 1, rm, LSL, 0);
    } else if (top <= 7) {                              /* MOV, CMP, ADD, SUB with 8 bits */
        static const int ops[4] = {MOV, CMP, ADD, SUB};
        unsigned rdn = hw >> 8 & 7;
        dp_imm(i, ops[top - 4], rdn, rdn, top == 5 ? 2 : 1, hw & 0xFF, 0);
    } else if (hw >> 10 == 0x10) {                      /* register operations */
        unsigned op = hw >> 6 & 15;
        switch (op) {
        case 2: case 3: case 4: case 7:
            i->op = OP_SHIFT_REG;
            i->rd = (uint8_t)rd;
            i->rn = (uint8_t)rd;
            i->rm = (uint8_t)rn;
            i->ra = (uint8_t)(op == 7 ? ROR : op - 2);
            i->s = 1;
            break;
        case 5: dp_reg(i, ADC, rd, rd, 1, rn, LSL, 0); break;
        case 6: dp_reg(i, SBC, rd, rd, 1, rn, LSL, 0); break;
        case 9: dp_imm(i, RSB, rd, rn, 1, 0, 0); break;     /* NEG: 0 - Rm */
        case 10: dp_reg(i, CMP, rd, rd, 2, rn, LSL, 0); break;
        case 11: dp_reg(i, CMN, rd, rd, 2, rn, LSL, 0); break;
        case 0: dp_reg(i, AND, rd, rd, 1, rn, LSL, 0); break;
        case 1: dp_reg(i, EOR, rd, rd, 1, rn, LSL, 0); break;
        case 8: dp_reg(i, TST, rd, rd, 2, rn, LSL, 0); break;
        case 12: dp_reg(i, ORR, rd, rd, 1, rn, LSL, 0); break;
        case 13:
            i->op = OP_MUL16;
            i->rd = (uint8_t)rd;
            i->rm = (uint8_t)rn;
            break;
        case 14: dp_reg(i, BIC, rd, rd, 1, rn, LSL, 0); break;
        default: dp_reg(i, MVN, rd, rd, 1, rn, LSL, 0); break;
        }
    } else if (hw >> 10 == 0x11) {                      /* high registers, BX, BLX */
        unsigned op = hw >> 8 & 3, m = hw >> 3 & 15, dn = (hw & 7) | (hw >> 4 & 8);
        if (op == 0)
            dp_reg(i, ADD, dn, dn, 0, m, LSL, 0);
        else if (op == 1)
            dp_reg(i, CMP, dn, dn, 2, m, LSL, 0);
        else if (op == 2)
            dp_reg(i, MOV, dn, 0, 0, m, LSL, 0);
        else {
            i->op = OP_BX;
            i->rm = (uint8_t)m;
            i->s = (uint8_t)(hw >> 7 & 1);
            i->cost = 3;
        }
    } else if (top == 9) {                              /* LDR literal */
        memory(i, 1, hw >> 8 & 7, 15, AT_LITERAL, (int32_t)(4 * (hw & 0xFF)), 4, 0);
        i->cost = 2;
    } else if (hw >> 12 == 5) {                         /* register offset */
        static const uint8_t sizes[8] = {4, 2, 1, 1, 4, 2, 1, 2};
        unsigned op = hw >> 9 & 7;
        memory(i, op > 2, rd, rn, AT_REG, 0, sizes[op], op == 3 || op == 7);
        i->rm = (uint8_t)rm;
        i->cost = 2;
    } else if (top >= 12 && top <= 17) {
        unsigned size = top <= 13 ? 4 : top <= 15 ? 1 : 2;
        memory(i, top & 1, rd, rn, AT_IMM, (int32_t)((hw >> 6 & 31) * size), size, 0);
        i->cost = 2;
    } else if (top == 18 || top == 19) {                /* SP relative */
        memory(i, top & 1, hw >> 8 & 7, 13, AT_IMM, (int32_t)(4 * (hw & 0xFF)), 4, 0);
        i->cost = 2;
    } else if (top == 20 || top == 21) {                /* ADR, ADD Rd,SP */
        i->op = OP_ADR;
        i->rd = (uint8_t)(hw >> 8 & 7);
        i->rn = top == 20 ? 15 : 13;
        i->imm = (int32_t)(4 * (hw & 0xFF));
    } else if (top == 24 || top == 25) {                /* STM, LDM: writeback like the decoder */
        multiple(i, top == 25, hw >> 8 & 7, hw & 0xFF, 0, 1);
    } else if ((top == 26 || top == 27) && (hw >> 8 & 15) < 14) {
        i->op = OP_BCOND;
        i->ra = (uint8_t)(hw >> 8 & 15);
        i->imm = sext(hw & 0xFF, 8) * 2;
    } else if (top == 28) {
        i->op = OP_B;
        i->imm = sext(hw & 0x7FF, 11) * 2;
        i->cost = 2;
    } else if (hw >> 12 == 11) {                        /* miscellaneous */
        if (hw >> 8 == 0xB0) {
            i->op = OP_ADD_SP;
            i->imm = (int32_t)(4 * (hw & 0x7F)) * (hw & 0x80 ? -1 : 1);
        } else if ((hw & 0x0500) == 0x0100) {           /* CBZ, CBNZ */
            i->op = OP_CBZ;
            i->rd = (uint8_t)rd;
            i->ra = (uint8_t)(hw >> 11 & 1);
            i->imm = (int32_t)(((hw >> 3 & 31) | (hw >> 4 & 32)) * 2);
        } else if (hw >> 9 == 0x5A || hw >> 9 == 0x5E) {/* PUSH, POP */
            int pop = hw >> 11 & 1;
            uint32_t mask = (hw & 0xFF) | (uint32_t)(hw >> 8 & 1) << (pop ? 15 : 14);
            multiple(i, pop, 13, mask, !pop, 1);
        } else if (hw >> 8 == 0xB2) {                   /* SXTH, SXTB, UXTH, UXTB */
            i->op = OP_EXTEND;
            i->rd = (uint8_t)rd;
            i->rn = 15;                                 /* nothing is added */
            i->rm = (uint8_t)rn;
            i->ra = 0;                                  /* rotation */
            i->s = (uint8_t)((hw >> 6 & 1 ? 8 : 16) | (hw >> 7 & 1 ? 0 : 64));
        } else if (hw >> 8 == 0xBA && (hw >> 6 & 3) != 2) {
            i->op = OP_REV;
            i->rd = (uint8_t)rd;
            i->rm = (uint8_t)rn;
            i->ra = (uint8_t)(hw >> 6 & 3);
        } else if (hw >> 8 == 0xBF) {
            if (hw & 15) {
                i->op = OP_IT;
                i->imm = (int32_t)(hw & 0xFF);
            } else if ((hw >> 4 & 15) < 2 || (hw >> 4 & 15) > 4) {
                i->op = OP_NOP;
            }
        }
    }
}

/* ThumbExpandImm_C: `carry` is set if the carry comes from bit 31 of the value. */
static uint32_t expand_imm(uint32_t imm12, int *carry)
{
    uint32_t byte = imm12 & 0xFF, value;
    unsigned rotation;

    *carry = 0;
    if (!(imm12 >> 10)) {
        switch (imm12 >> 8) {
        case 0: return byte;
        case 1: return byte << 16 | byte;
        case 2: return byte << 24 | byte << 8;
        default: return byte * 0x01010101u;
        }
    }
    rotation = imm12 >> 7;                              /* 8 to 31 */
    value = byte | 0x80;
    *carry = 1;
    return value >> rotation | value << (32 - rotation);
}

static void float_op(pv_insn *i, int op, unsigned rd, unsigned rn, unsigned rm, unsigned ra, unsigned cost)
{
    i->op = (uint8_t)op;
    i->rd = (uint8_t)rd;
    i->rn = (uint8_t)rn;
    i->rm = (uint8_t)rm;
    i->ra = (uint8_t)ra;
    i->cost = (uint8_t)cost;
}

static void decode_fpu(uint32_t hw, uint32_t hw2, pv_insn *i)
{
    unsigned dbl = hw2 >> 8 & 1;
    unsigned d = (hw2 >> 12) << 1 | (hw >> 6 & 1), n = (hw & 15) << 1 | (hw2 >> 7 & 1), m = (hw2 & 15) << 1 | (hw2 >> 5 & 1);
    unsigned dd = (hw >> 6 & 1) << 4 | hw2 >> 12, dm = (hw2 >> 5 & 1) << 4 | (hw2 & 15);
    unsigned rt = hw2 >> 12, rn = hw & 15;

    if (hw >> 8 == 0xEE && (hw2 >> 4 & 1)) {            /* one register to or from the CPU */
        unsigned op = hw >> 5 & 7, load = hw >> 4 & 1, index;
        if (op == 7 && rn == 1 && !dbl) {               /* VMRS, VMSR */
            if (!load && rt != 15)
                float_op(i, OP_VMSR, rt, 0, 0, 0, 1);
            else if (load)
                float_op(i, OP_VMRS, rt, 0, 0, 0, 1);
            return;
        }
        if (dbl && op < 2) {
            unsigned number = (hw2 >> 7 & 1) << 4 | rn;
            if (number > 15)
                return;
            index = 2 * number + op;
        } else if (!dbl && op == 0) {
            index = n;
        } else {
            return;
        }
        if (rt == 15)
            return;
        float_op(i, load ? OP_VMOV_FROM_S : OP_VMOV_TO_S, rt, index, 0, 0, 1);
        return;
    }
    if (hw >> 8 == 0xEE) {                              /* data processing */
        unsigned op = hw >> 4 & 0xB, low = hw2 >> 6 & 1, kind = hw & 15, top = hw2 >> 7 & 1;
        if (dbl)
            return;
        if (op == 2 && !low) {
            float_op(i, OP_VBIN, d, n, m, 0, 1);        /* 0 mul, 1 add, 2 sub, 3 div, 4 negated mul */
        } else if (op == 3) {
            float_op(i, OP_VBIN, d, n, m, low ? 2 : 1, 1);
        } else if (op == 8 && !low) {
            float_op(i, OP_VBIN, d, n, m, 3, 14);
        } else if (op == 2) {
            float_op(i, OP_VBIN, d, n, m, 4, 1);
        } else if (op <= 1) {
            float_op(i, OP_VMLA, d, n, m, (op ? 1 : 0) | (low ? 2 : 0), 3);
        } else if (op == 9 || op == 10) {
            float_op(i, OP_VFMA, d, n, m, (op == 9 ? 1 : 0) | (low ? 2 : 0), 3);
        } else if (op != 11) {
            return;
        } else if (!low) {
            unsigned imm8 = (hw & 15) << 4 | (hw2 & 15);
            float_op(i, OP_VIMM, d, 0, 0, 0, 1);
            i->imm = (int32_t)((uint32_t)(imm8 >> 7) << 31 | (imm8 >> 6 & 1 ? 0x1Fu : 0x20u) << 25 | (imm8 & 0x3F) << 19);
        } else if (kind == 0 || kind == 1) {            /* VMOV, VABS, VNEG, VSQRT */
            float_op(i, OP_VUNARY, d, 0, m, kind * 2 + top, kind && top ? 14 : 1);
        } else if (kind == 8) {
            float_op(i, OP_VITOF, d, 0, m, top, 1);
        } else if (kind == 12 || kind == 13) {
            float_op(i, OP_VFTOI, d, 0, m, (kind == 13) | top << 1, 1);
        } else if (kind == 4 || kind == 5) {
            float_op(i, OP_VCMP, d, 0, m, (kind == 5) | top << 1, 1);
        }
        return;
    }
    if ((hw & 0xFFE0) == 0xEC40) {                      /* two registers */
        unsigned first;
        if (dbl && dm > 15)
            return;
        first = dbl ? 2 * dm : m;
        if (first == 31 || !(hw2 >> 4 & 1) || rt == 15 || rn == 15)
            return;
        float_op(i, OP_VTWO, rt, rn, first, hw >> 4 & 1, 2);
        return;
    }
    {                                                   /* load and store */
        unsigned p = hw >> 8 & 1, u = hw >> 7 & 1, w = hw >> 5 & 1, load = hw >> 4 & 1;
        unsigned first, words = hw2 & 0xFF;
        int32_t offset = (int32_t)(4 * words);
        if (dbl && dd > 15)
            return;
        first = dbl ? 2 * dd : d;
        if (p && !w) {                                  /* VLDR, VSTR */
            unsigned count = 1 + dbl;
            if (first + count > 32)
                return;
            float_op(i, load ? OP_VLDR : OP_VSTR, first, rn, count, 0, 1 + count);
            i->imm = u ? offset : -offset;
            return;
        }
        if (p == u || (dbl && (words & 1)) || !words || first + words > 32 || rn == 15)
            return;
        float_op(i, load ? OP_VLDM : OP_VSTM, first, rn, words, p | w << 1, 1 + words);
        i->imm = offset;
    }
}

/* Returns whether the instruction belongs to the DSP extension; `i` stays for Python if it is rare. */
static int decode_dsp(uint32_t hw, uint32_t hw2, pv_insn *i)
{
    unsigned rn = hw & 15, rd = hw2 >> 8 & 15, rm = hw2 & 15, ra = hw2 >> 12, op2 = hw2 >> 4 & 15;
    int usable = rn != 15 && rm != 15 && rd != 15 && rd != 13;

    i->rd = (uint8_t)rd;
    i->rn = (uint8_t)rn;
    i->rm = (uint8_t)rm;
    i->ra = (uint8_t)ra;
    if (hw >> 8 == 0xFA && hw2 >> 12 == 15) {
        unsigned op = hw >> 4 & 15;
        if (op >= 8 && op2 < 8 && (op2 & 3) != 3 && (op & 7) != 3 && (op & 7) != 7) {
            if (usable) {
                i->op = OP_PARALLEL;
                i->ra = (uint8_t)(op & 7);
                i->s = (uint8_t)op2;
            }
            return 1;
        }
        if (op == 8 && op2 >= 8 && op2 < 12) {
            if (usable) {
                i->op = OP_QADD;
                i->s = (uint8_t)(op2 & 3);
            }
            return 1;
        }
        if (op == 10 && op2 == 8) {
            if (usable)
                i->op = OP_SEL;
            return 1;
        }
        if ((op == 2 || op == 3) && op2 >= 8 && op2 < 12) {
            if (rm != 15 && rd != 15 && rd != 13) {
                i->op = OP_XT16;
                i->ra = (uint8_t)(8 * (op2 & 3));
                i->s = (uint8_t)(op == 2);
            }
            return 1;
        }
        return 0;
    }
    if (((hw & 0xFFF0) == 0xF320 || (hw & 0xFFF0) == 0xF3A0) && !(hw2 & 0xF0F0)) {
        if (usable) {
            i->op = OP_SAT16;
            i->ra = (uint8_t)(hw2 & 15);
            i->s = (uint8_t)!(hw & 0x80);
        }
        return 1;
    }
    if (hw >> 7 == 0x1F6) {
        unsigned op = hw >> 4 & 7;
        i->s = (uint8_t)op2;
        if (op == 1 && op2 < 4) {
            if (usable)
                i->op = OP_SMULXY;
        } else if (op == 3 && op2 < 2) {
            if (usable)
                i->op = OP_SMULWY;
        } else if ((op == 2 || op == 4) && op2 < 2) {
            if (usable) {
                i->op = OP_SMUAD;
                i->s = (uint8_t)(op2 | (op == 2 ? 0 : 2));
            }
        } else if (op == 6 && op2 < 2) {
            if (usable && ra != 15)
                i->op = OP_SMMLS;
        } else if (op == 7 && op2 == 0) {
            if (usable)
                i->op = OP_USAD8;
        } else {
            return 0;
        }
        return 1;
    }
    if (hw >> 7 == 0x1F7 && ((hw >> 4 & 7) == 4 || (hw >> 4 & 7) == 5) && op2 >= 8) {
        unsigned subtract = hw >> 4 & 1;
        i->s = (uint8_t)(op2 | subtract << 4);
        if (op2 < 12 && !subtract) {
            if (usable && ra != 15 && ra != 13)
                i->op = OP_SMLALXY;
        } else if (op2 == 12 || op2 == 13) {
            if (usable && ra != 15 && ra != 13)
                i->op = OP_SMLALD;
        } else {
            return 0;
        }
        return 1;
    }
    return 0;
}

static void decode_data32(pv_insn *i, unsigned op, unsigned rd, unsigned rn, unsigned s, int reg, uint32_t value,
                          int carry, unsigned rm, int kind, unsigned amount)
{
    static const int ops[15] = {AND, BIC, ORR, ORN, EOR, -1, -1, -1, ADD, -1, ADC, SBC, -1, SUB, RSB};
    int code;

    if (op > 14 || ops[op] < 0 || (rd == 15 && !s))
        return;
    code = ops[op];
    if (rn == 15) {
        if (op == 2)
            code = MOV;
        else if (op == 3)
            code = MVN;
        else if (op < 5)
            return;
    }
    if (rd == 15)                                       /* TST, TEQ, CMN, CMP and the like only set flags */
        code = code == AND ? TST : code == EOR ? TEQ : code == ADD ? CMN : code == SUB ? CMP : -1;
    if (code < 0)
        return;
    if (reg)
        dp_reg(i, code, rd, rn, s ? 2 : 0, rm, kind, amount);
    else
        dp_imm(i, code, rd, rn, s ? 2 : 0, value, carry);
}

static void decode32(uint32_t hw, uint32_t hw2, pv_insn *i)
{
    unsigned rn = hw & 15, rd = hw2 >> 8 & 15, rm = hw2 & 15, rt = hw2 >> 12, group = hw >> 11;
    unsigned s = hw >> 4 & 1;

    i->size = 4;
    i->cost = 1;
    if (hw >> 10 == 0x3B && (hw2 >> 9 & 7) == 5 && hw >> 8 != 0xEF) {
        decode_fpu(hw, hw2, i);
        return;
    }
    if (decode_dsp(hw, hw2, i))
        return;
    if (group == 29) {
        if (hw >> 10 & 1)
            return;
        if (hw >> 9 & 1) {                              /* shifted register */
            unsigned kind = hw2 >> 4 & 3, amount = (hw2 >> 10 & 0x1C) | (hw2 >> 6 & 3);
            int rrx = kind == 3 && !amount;
            if (!amount && (kind == 1 || kind == 2))
                amount = 32;
            if (rm == 15)
                return;
            if ((hw >> 5 & 15) == 6) {                  /* PKH */
                if ((hw2 & 0x10) || rn == 15 || rd == 15)
                    return;
                i->op = OP_PKH;
                i->rd = (uint8_t)rd;
                i->rn = (uint8_t)rn;
                i->rm = (uint8_t)rm;
                i->ra = (uint8_t)(hw2 >> 5 & 1);
                i->imm = (int32_t)amount;
                return;
            }
            decode_data32(i, hw >> 5 & 15, rd, rn, s, 1, 0, 0, rm, rrx ? RRX : (int)kind, amount);
            return;
        }
        if (!(hw >> 6 & 1)) {                           /* LDM, STM */
            multiple(i, (int)s, rn, hw2, (hw >> 7 & 3) == 2, hw >> 5 & 1);
            return;
        }
        {
            unsigned p = hw >> 8 & 1, u = hw >> 7 & 1, w = hw >> 5 & 1;
            if (!p && !w) {
                if ((hw & 0xFFF0) == 0xE8D0 && hw2 >> 5 == 0x780) {     /* TBB, TBH */
                    if (rm == 15)
                        return;
                    i->op = OP_TB;
                    i->rn = (uint8_t)rn;
                    i->rm = (uint8_t)rm;
                    i->ra = (uint8_t)(hw2 >> 4 & 1);
                    i->cost = 3;
                } else {                                /* exclusive access */
                    unsigned size = 4, status = rd;
                    int32_t offset = 0;
                    if (!u) {
                        offset = (int32_t)(4 * (hw2 & 0xFF));
                    } else {
                        unsigned kind = hw2 >> 4 & 15;
                        size = kind == 4 ? 1 : kind == 5 ? 2 : 0;
                        status = rm;
                        if (!size)
                            return;
                    }
                    if (rn == 15 || rt == 15 || (!s && status == 15))
                        return;
                    i->op = s ? OP_LDREX : OP_STREX;
                    i->rd = (uint8_t)rt;
                    i->rn = (uint8_t)rn;
                    i->rm = (uint8_t)status;
                    i->s = (uint8_t)size;
                    i->imm = offset;
                    i->cost = 2;
                }
                return;
            }
            if (rt == 15 || rd == 15 || (w && rn == 15))
                return;
            i->op = s ? OP_LDRD : OP_STRD;
            i->rd = (uint8_t)rt;
            i->rm = (uint8_t)rd;
            i->rn = (uint8_t)rn;
            i->ra = (uint8_t)p;
            i->s = (uint8_t)w;
            i->imm = (int32_t)(4 * (hw2 & 0xFF)) * (u ? 1 : -1);
            i->cost = 3;
            return;
        }
    }
    if (group == 30) {
        uint32_t imm12;
        unsigned op, lsb, last;
        if (hw2 >> 15) {                                /* branches and system instructions */
            uint32_t sign = hw >> 10 & 1, j1 = hw2 >> 13 & 1, j2 = hw2 >> 11 & 1;
            if (hw2 >> 12 & 1) {                        /* B.W, BL */
                uint32_t i1 = 1 - (j1 ^ sign), i2 = 1 - (j2 ^ sign);
                i->imm = sext(sign << 24 | i1 << 23 | i2 << 22 | (hw & 0x3FF) << 12 | (hw2 & 0x7FF) << 1, 25);
                i->op = hw2 >> 14 & 1 ? OP_BL : OP_B;
                i->cost = hw2 >> 14 & 1 ? 3 : 2;
                return;
            }
            if (hw2 >> 14 & 1)
                return;
            if ((hw >> 6 & 15) < 14) {
                i->op = OP_BCOND;
                i->ra = (uint8_t)(hw >> 6 & 15);
                i->imm = sext(sign << 20 | j2 << 19 | j1 << 18 | (hw & 0x3F) << 12 | (hw2 & 0x7FF) << 1, 21);
                return;
            }
            op = hw >> 4 & 0x7F;
            if (op == 0x3A && (hw2 & 0xFF) < 2)         /* NOP.W, YIELD.W */
                i->op = OP_NOP;
            else if (op == 0x3B)                        /* CLREX, DSB, DMB, ISB */
                i->op = (hw2 >> 4 & 15) == 2 ? OP_CLREX : OP_NOP;
            return;
        }
        imm12 = (hw >> 10 & 1) << 11 | (hw2 >> 12 & 7) << 8 | (hw2 & 0xFF);
        if (!(hw >> 9 & 1)) {                           /* modified immediate */
            int carry;
            uint32_t value = expand_imm(imm12, &carry);
            decode_data32(i, hw >> 5 & 15, rd, rn, s, 0, value, carry, 0, 0, 0);
            return;
        }
        op = hw >> 4 & 31;
        lsb = (hw2 >> 10 & 0x1C) | (hw2 >> 6 & 3);
        last = hw2 & 31;
        if (rd == 15)
            return;
        i->rd = (uint8_t)rd;
        i->rn = (uint8_t)rn;
        if (op == 0 || op == 10) {                      /* ADDW, SUBW, ADR.W */
            i->op = OP_ADD_WIDE;
            i->imm = op ? -(int32_t)imm12 : (int32_t)imm12;
        } else if (op == 4 || op == 12) {
            i->op = op == 4 ? OP_MOVW : OP_MOVT;
            i->imm = (int32_t)(rn << 12 | imm12);
        } else if (rn == 15 && op != 22) {
            return;
        } else if (op == 16 || op == 18 || op == 24 || op == 26) {      /* SSAT, USAT */
            i->op = OP_SAT;
            i->ra = (uint8_t)(op & 2 ? ASR : LSL);
            i->rm = (uint8_t)lsb;
            i->s = (uint8_t)(op < 24);
            i->imm = (int32_t)last;
        } else if (op == 20 || op == 28) {              /* SBFX, UBFX */
            i->op = OP_BFX;
            i->rm = (uint8_t)lsb;
            i->s = (uint8_t)(op == 20);
            i->imm = (int32_t)(last + 1);
        } else if (op == 22 && last >= lsb) {           /* BFI, BFC */
            i->op = OP_BFI;
            i->rm = (uint8_t)lsb;
            i->imm = (int32_t)(uint32_t)((((uint64_t)1 << (last + 1)) - 1) & ~(((uint64_t)1 << lsb) - 1));
        }
        return;
    }
    /* group 31 */
    if (!(hw >> 9 & 3)) {                               /* single load and store */
        unsigned size_code = hw >> 5 & 3, load = hw >> 4 & 1, sign = hw >> 8 & 1, size;
        if (size_code == 3 || (sign && size_code == 2))
            return;
        size = 1u << size_code;
        if (load && rt == 15 && size < 4) {             /* PLD, PLI */
            i->op = OP_NOP;
            return;
        }
        if (!load && rt == 15)
            return;
        i->cost = 2;
        if (rn == 15) {
            if (load)
                memory(i, 1, rt, 15, AT_LITERAL, (int32_t)(hw2 & 0xFFF) * (hw >> 7 & 1 ? 1 : -1), size, (int)sign);
            return;
        }
        if (hw >> 7 & 1) {
            memory(i, (int)load, rt, rn, AT_IMM, (int32_t)(hw2 & 0xFFF), size, (int)sign);
        } else if (!(hw2 >> 11 & 1)) {
            if ((hw2 >> 6 & 31) || rm == 15)
                return;
            memory(i, (int)load, rt, rn, AT_REG, (int32_t)(hw2 >> 4 & 3), size, (int)sign);
            i->rm = (uint8_t)rm;
        } else {
            unsigned p = hw2 >> 10 & 1, u = hw2 >> 9 & 1, w = hw2 >> 8 & 1;
            if (!p && !w)
                return;
            memory(i, (int)load, rt, rn, p && !w ? AT_IMM : p ? AT_PRE : AT_POST,
                   (int32_t)(hw2 & 0xFF) * (u ? 1 : -1), size, (int)sign);
        }
        return;
    }
    if (hw >> 8 == 0xFA) {                              /* register data processing */
        unsigned op = hw >> 4 & 15, op2 = hw2 >> 4 & 15;
        if (rm == 15 || rd == 15 || rd == 13)
            return;
        i->rd = (uint8_t)rd;
        i->rn = (uint8_t)rn;
        i->rm = (uint8_t)rm;
        if (!op2 && op < 8) {
            if (rn == 15)
                return;
            i->op = OP_SHIFT_REG;
            i->ra = (uint8_t)(op >> 1);
            i->s = s ? 2 : 0;
        } else if ((op2 & 8) && (op == 0 || op == 1 || op == 4 || op == 5)) {
            i->op = OP_EXTEND;
            i->ra = (uint8_t)(8 * (op2 & 3));
            i->s = (uint8_t)((op & 4 ? 8 : 16) | (op & 1 ? 0 : 64));
        } else if (op == 9 && (op2 & 0xC) == 8) {
            i->op = OP_REV;
            i->ra = (uint8_t)(op2 & 3);
        } else if (op == 11 && op2 == 8) {
            i->op = OP_CLZ;
        }
        return;
    }
    if (hw >> 7 == 0x1F6 || hw >> 7 == 0x1F7) {
        unsigned op = hw >> 4 & 7, op2 = hw2 >> 4 & 15;
        if (rn == 15 || rm == 15 || rd == 15 || rd == 13)
            return;
        i->rd = (uint8_t)rd;
        i->rn = (uint8_t)rn;
        i->rm = (uint8_t)rm;
        i->ra = (uint8_t)rt;
        i->s = (uint8_t)op2;
        if (hw >> 7 == 0x1F6) {
            if (!op && op2 < 2) {                       /* MUL, MLA, MLS */
                if (op2 && rt == 15)
                    return;
                i->op = OP_MLA;
                i->cost = rt == 15 ? 1 : 2;
            } else if (op == 5 && op2 < 2) {
                i->op = OP_SMMUL;
            }
        } else if ((op == 1 || op == 3) && op2 == 15) {
            i->op = OP_DIV;
            i->s = (uint8_t)(op == 1);
            i->cost = 6;
        } else if ((!(op & 1) && !op2) || (op == 6 && op2 == 6)) {
            if (rt == 15 || rt == 13)
                return;
            i->op = OP_MULL;
            i->s = (uint8_t)((op == 0 || op == 4) | (op >= 4) << 1 | (op2 == 6) << 2);
        }
    }
}

/* A 32-bit instruction that a Cortex-M3 does not have, as `_needs_m4` of thumb_decode.py. */
static int needs_m4(uint32_t hw, uint32_t hw2)
{
    unsigned op = hw >> 4 & 15, op2 = hw2 >> 4 & 15, low = op & 7;

    if ((hw & 0xEC00) == 0xEC00 || (hw & 0xFFE0) == 0xEAC0)         /* coprocessor and FPU, PKH */
        return 1;
    if (((hw & 0xFFF0) == 0xF320 || (hw & 0xFFF0) == 0xF3A0) && !(hw2 & 0xF0F0))        /* SSAT16, USAT16 */
        return 1;
    if (hw >> 8 == 0xFA)
        return !((op < 8 && !op2) || ((op == 0 || op == 1 || op == 4 || op == 5) && op2 >= 8 && (hw & 15) == 15) ||
                 (op == 9 && op2 >= 8 && op2 < 12) || (op == 11 && op2 == 8));
    if (hw >> 7 == 0x1F6)
        return low != 0 || op2 > 1;
    if (hw >> 7 == 0x1F7)
        return !((op2 == 0 && (low == 0 || low == 2 || low == 4 || low == 6)) || (op2 == 15 && (low == 1 || low == 3)));
    return 0;
}

/* `off` is checked: at least two bytes of flash are there. */
static void decode(const pv_arm *a, uint32_t off, pv_insn *i)
{
    uint32_t hw = pv_load(a->flash + off, 2);

    memset(i, 0, sizeof *i);
    if (hw >> 11 >= 29) {
        if (a->flash_len - off >= 4) {
            uint32_t hw2 = pv_load(a->flash + off + 2, 2);
            if (!(a->m3 && needs_m4(hw, hw2)))
                decode32(hw, hw2, i);
        }
    } else {
        decode16(hw, i);
    }
    if (i->op == OP_UNKNOWN)
        i->op = OP_PYTHON;
}

/* ------------------------------------------------------------------------------------ floating point */

static inline float to_float(uint32_t bits)
{
    float f;
    memcpy(&f, &bits, 4);
    return f;
}

static inline uint32_t float_bits(float f)
{
    uint32_t bits;
    memcpy(&bits, &f, 4);
    return bits;
}

static inline int is_nan(uint32_t bits)
{
    return (bits & 0x7FFFFFFF) > INFINITY_BITS;
}

static uint32_t flush(const pv_arm *a, uint32_t bits)
{
    return (a->fpscr >> 24 & 1) && !(bits & INFINITY_BITS) ? bits & SIGN : bits;
}

static uint32_t round_single(pv_arm *a, double value)
{
    float y = (float)value;
    if (isinf(y) && !isinf(value)) {
        a->fpscr |= OFC;
        return value < 0 ? SIGN | INFINITY_BITS : INFINITY_BITS;
    }
    return flush(a, float_bits(y));
}

static uint32_t pick_nan(pv_arm *a, const uint32_t *operands, int count)
{
    uint32_t signalling = 0, first = 0;
    int k, have_signalling = 0, have = 0;

    for (k = 0; k < count; k++) {
        uint32_t x = operands[k];
        if (!is_nan(x))
            continue;
        if (!(x & QUIET) && !have_signalling) {
            signalling = x;
            have_signalling = 1;
        }
        if (!have) {
            first = x;
            have = 1;
        }
    }
    if (have_signalling)
        a->fpscr |= IOC;
    if (a->fpscr >> 25 & 1)
        return DEFAULT_NAN;
    return (have_signalling ? signalling : first) | QUIET;
}

static uint32_t invalid(pv_arm *a)
{
    a->fpscr |= IOC;
    return DEFAULT_NAN;
}

static uint32_t nan2(pv_arm *a, uint32_t x, uint32_t y)
{
    uint32_t operands[2];
    operands[0] = x;
    operands[1] = y;
    return pick_nan(a, operands, 2);
}

static uint32_t fp_add(pv_arm *a, uint32_t x, uint32_t y)
{
    x = flush(a, x);
    y = flush(a, y);
    if (is_nan(x) || is_nan(y))
        return nan2(a, x, y);
    if ((x & 0x7FFFFFFF) == INFINITY_BITS && (y & 0x7FFFFFFF) == INFINITY_BITS && x != y)
        return invalid(a);
    return round_single(a, (double)to_float(x) + (double)to_float(y));
}

static uint32_t fp_sub(pv_arm *a, uint32_t x, uint32_t y)
{
    return is_nan(x) || is_nan(y) ? nan2(a, x, y) : fp_add(a, x, y ^ SIGN);
}

static uint32_t fp_mul(pv_arm *a, uint32_t x, uint32_t y)
{
    double p, q;
    x = flush(a, x);
    y = flush(a, y);
    if (is_nan(x) || is_nan(y))
        return nan2(a, x, y);
    p = to_float(x);
    q = to_float(y);
    if ((isinf(p) && q == 0) || (isinf(q) && p == 0))
        return invalid(a);
    return round_single(a, p * q);
}

static uint32_t fp_div(pv_arm *a, uint32_t x, uint32_t y)
{
    double p, q;
    x = flush(a, x);
    y = flush(a, y);
    if (is_nan(x) || is_nan(y))
        return nan2(a, x, y);
    p = to_float(x);
    q = to_float(y);
    if ((isinf(p) && isinf(q)) || (p == 0 && q == 0))
        return invalid(a);
    if (q == 0) {
        if (!isinf(p))
            a->fpscr |= DZC;
        return ((x ^ y) & SIGN) | INFINITY_BITS;
    }
    return round_single(a, p / q);
}

static uint32_t fp_sqrt(pv_arm *a, uint32_t x)
{
    x = flush(a, x);
    if (is_nan(x))
        return pick_nan(a, &x, 1);
    if ((x & SIGN) && x != SIGN)
        return invalid(a);
    return x != SIGN ? round_single(a, sqrt((double)to_float(x))) : x;
}

static uint32_t fp_fused(pv_arm *a, uint32_t d, uint32_t n, uint32_t m)
{
    double x, y, z, product, total;
    int undefined;

    d = flush(a, d);
    n = flush(a, n);
    m = flush(a, m);
    x = to_float(n);
    y = to_float(m);
    z = to_float(d);
    undefined = (isinf(x) && y == 0) || (isinf(y) && x == 0);
    if (is_nan(d) || is_nan(n) || is_nan(m)) {
        uint32_t operands[3];
        if (undefined && is_nan(d) && (d & QUIET))
            return invalid(a);
        operands[0] = d;
        operands[1] = n;
        operands[2] = m;
        return pick_nan(a, operands, 3);
    }
    if (undefined || (isinf(z) && (isinf(x) || isinf(y)) && (x * y > 0) != (z > 0)))
        return invalid(a);
    product = x * y;                                    /* exact: 48 bits */
    total = product + z;
    if (isfinite(total) && total != 0) {
        double part = total - product, lost = (product - (total - part)) + (z - part);
        if (lost != 0) {                                /* round to odd, then once to single */
            int64_t raw;
            memcpy(&raw, &total, 8);
            if (!(raw & 1)) {
                raw += (lost > 0) == (total > 0) ? 1 : -1;
                memcpy(&total, &raw, 8);
            }
        }
    }
    return round_single(a, total);
}

static void fp_compare(pv_arm *a, uint32_t x, uint32_t y, int signalling)
{
    uint32_t flags;
    x = flush(a, x);
    y = flush(a, y);
    if (is_nan(x) || is_nan(y)) {
        if (signalling || (is_nan(x) && !(x & QUIET)) || (is_nan(y) && !(y & QUIET)))
            a->fpscr |= IOC;
        flags = 3;
    } else {
        double p = to_float(x), q = to_float(y);
        flags = p == q ? 6 : p < q ? 8 : 2;
    }
    a->fpscr = (a->fpscr & 0x0FFFFFFF) | flags << 28;
}

static uint32_t fp_to_integer(pv_arm *a, uint32_t bits, int is_signed, int to_zero)
{
    double low = is_signed ? -2147483648.0 : 0.0, high = is_signed ? 2147483647.0 : 4294967295.0, x, value;
    unsigned mode;

    bits = flush(a, bits);
    if (is_nan(bits)) {
        a->fpscr |= IOC;
        return 0;
    }
    x = to_float(bits);
    if (isinf(x)) {
        value = x > 0 ? high + 1 : low - 1;
    } else {
        mode = to_zero ? 3 : a->fpscr >> 22 & 3;
        value = mode == 0 ? nearbyint(x) : mode == 1 ? ceil(x) : mode == 2 ? floor(x) : trunc(x);
    }
    if (!(value >= low && value <= high)) {
        a->fpscr |= IOC;
        value = value < low ? low : high;
    }
    return (uint32_t)(int64_t)value;
}

/* --------------------------------------------------------------------------------------- execution */

static inline uint8_t *writable(const pv_arm *a, uint32_t address, uint32_t size)
{
    uint32_t off = address - SRAM;
    if (off <= a->sram_len - size)
        return a->sram + off;
    off = address - CCM;
    if (a->ccm_len && off <= a->ccm_len - size)     /* not every chip has this RAM */
        return a->ccm + off;
    return NULL;
}

static inline const uint8_t *readable(const pv_arm *a, uint32_t address, uint32_t size)
{
    uint32_t off = address - SRAM;
    if (off <= a->sram_len - size)
        return a->sram + off;
    off = address - FLASH;
    if (off <= a->flash_len - size)
        return a->flash + off;
    if (address <= a->flash_len - size)                 /* the flash also appears at 0 */
        return a->flash + address;
    off = address - CCM;
    if (a->ccm_len && off <= a->ccm_len - size)     /* not every chip has this RAM */
        return a->ccm + off;
    return NULL;
}

static inline void put(pv_arm *a, uint8_t *to, uint32_t value, unsigned size)
{
    a->changes += (uint64_t)pv_store(to, value, size);
}

static inline void set_s(pv_arm *a, unsigned index, uint32_t value)
{
    a->changes += a->s[index & 31] != value;
    a->s[index & 31] = value;
}

static inline void set_reg(pv_arm *a, unsigned rd, uint32_t value)
{
    a->r[rd] = rd == 15 ? value & ~1u : rd == 13 ? value & ~3u : value;
}

static uint32_t shift(uint32_t value, int kind, uint32_t amount, uint32_t *carry)
{
    if (!amount)
        return value;
    if (kind == LSL) {
        if (amount > 32) {
            *carry = 0;
            return 0;
        }
        *carry = value >> (32 - amount) & 1;            /* amount 1 to 32 */
        return amount < 32 ? value << amount : 0;
    }
    if (kind == LSR) {
        if (amount > 32) {
            *carry = 0;
            return 0;
        }
        *carry = value >> (amount - 1) & 1;
        return amount < 32 ? value >> amount : 0;
    }
    if (kind == ASR) {
        int64_t wide = (int32_t)value;
        if (amount > 32)
            amount = 32;
        *carry = (uint32_t)(wide >> (amount - 1)) & 1;
        return (uint32_t)(wide >> amount);
    }
    amount &= 31;
    if (amount)
        value = value >> amount | value << (32 - amount);
    *carry = value >> 31;
    return value;
}

static inline void set_nz(pv_arm *a, uint32_t value)
{
    a->n = value >> 31;
    a->z = !value;
}

static inline uint32_t add_carry(pv_arm *a, uint32_t x, uint32_t y, uint32_t carry, int flags)
{
    uint64_t total = (uint64_t)x + y + carry;
    uint32_t value = (uint32_t)total;
    if (flags) {
        set_nz(a, value);
        a->c = (uint32_t)(total >> 32) != 0;
        a->v = (~(x ^ y) & (x ^ value)) >> 31;
    }
    return value;
}

static void data_processing(pv_arm *a, const pv_insn *i, unsigned op, uint32_t x, uint32_t y, uint32_t carry, int flags)
{
    uint32_t value;
    int logical = 0, discard = 0;

    switch (op) {
    case AND: value = x & y; logical = 1; break;
    case BIC: value = x & ~y; logical = 1; break;
    case ORR: value = x | y; logical = 1; break;
    case ORN: value = x | ~y; logical = 1; break;
    case EOR: value = x ^ y; logical = 1; break;
    case MOV: value = y; logical = 1; break;
    case MVN: value = ~y; logical = 1; break;
    case TST: value = x & y; logical = 1; discard = 1; break;
    case TEQ: value = x ^ y; logical = 1; discard = 1; break;
    case ADD: value = add_carry(a, x, y, 0, flags); break;
    case ADC: value = add_carry(a, x, y, a->c != 0, flags); break;
    case SBC: value = add_carry(a, x, ~y, a->c != 0, flags); break;
    case SUB: value = add_carry(a, x, ~y, 1, flags); break;
    case RSB: value = add_carry(a, ~x, y, 1, flags); break;
    case CMN: value = add_carry(a, x, y, 0, flags); discard = 1; break;
    default: value = add_carry(a, x, ~y, 1, flags); discard = 1; break;        /* CMP */
    }
    if (logical && flags) {
        set_nz(a, value);
        a->c = carry;
    }
    if (!discard)
        set_reg(a, i->rd, value);
}

static int condition(const pv_arm *a, unsigned cond)
{
    int result;
    switch (cond >> 1) {
    case 0: result = a->z != 0; break;
    case 1: result = a->c != 0; break;
    case 2: result = a->n != 0; break;
    case 3: result = a->v != 0; break;
    case 4: result = a->c && !a->z; break;
    case 5: result = a->n == a->v; break;
    case 6: result = a->n == a->v && !a->z; break;
    default: return 1;
    }
    return result != (int)(cond & 1);
}

static inline int32_t half(uint32_t value, unsigned which)
{
    return sext(value >> (which ? 16 : 0), 16);
}

static int32_t saturate(pv_arm *a, int64_t value, unsigned bits)
{
    int64_t limit = (int64_t)1 << (bits - 1);
    if (value >= -limit && value < limit)
        return (int32_t)value;
    a->q = 1;
    return (int32_t)(value > 0 ? limit - 1 : -limit);
}

/* An arithmetic shift of a negative number, without implementation defined behaviour. */
static inline int64_t floor_shift(int64_t value, unsigned amount)
{
    return value < 0 ? ~(~value >> amount) : value >> amount;
}

static uint32_t parallel(pv_arm *a, unsigned operation, unsigned kind, int is_unsigned, uint32_t x, uint32_t y)
{
    static const uint8_t minus[8] = {0, 0, 1, 0, 15, 3, 2, 0};          /* one bit per lane: subtract */
    unsigned bits = operation == 0 || operation == 4 ? 8 : 16, lanes = 32 / bits, k;
    uint32_t mask = (1u << bits) - 1, out = 0, ge = 0;

    for (k = 0; k < lanes; k++) {
        /* ASX and SAX cross the halves of the second operand */
        unsigned other = operation == 2 || operation == 6 ? lanes - 1 - k : k;
        int32_t p = (int32_t)(x >> k * bits & mask), r = (int32_t)(y >> other * bits & mask), value;
        int sub = minus[operation & 7] >> k & 1;
        if (!is_unsigned) {
            p = sext((uint32_t)p, bits);
            r = sext((uint32_t)r, bits);
        }
        value = sub ? p - r : p + r;
        if (kind == 0) {
            if (value >= (is_unsigned && !sub ? 1 << bits : 0))
                ge |= (bits == 8 ? 1u : 3u) << k * bits / 8;
        } else if (kind == 1) {
            int32_t low = is_unsigned ? 0 : -(1 << (bits - 1)), high = is_unsigned ? (int32_t)mask : (1 << (bits - 1)) - 1;
            value = value < low ? low : value > high ? high : value;
        } else {
            value = (int32_t)floor_shift(value, 1);
        }
        out |= ((uint32_t)value & mask) << k * bits;
    }
    if (kind == 0)
        a->ge = ge;
    return out;
}

/* On its own: its array would cost every instruction a stack check. */
static PV_NOINLINE int load_multiple(pv_arm *a, const pv_insn *i)
{
    uint32_t *r = a->r;
    uint32_t mask = (uint32_t)i->imm & 0xFFFF, bytes = 4 * count_bits(mask), base = r[i->rn & 15];
    uint32_t address = i->ra ? base - bytes : base, values[16];
    unsigned k, n = 0;

    for (k = 0; k < 16; k++)
        if (mask >> k & 1) {
            const uint8_t *from = readable(a, address + 4 * n, 4);
            if (!from)
                return PV_BAIL;
            values[n++] = pv_load(from, 4);
        }
    if ((mask & 0x8000) && n && (values[n - 1] >= RETURNS || !(values[n - 1] & 1)))
        return PV_BAIL;
    if (i->s && !(mask >> i->rn & 1))
        r[i->rn & 15] = i->ra ? base - bytes : base + bytes;
    for (k = 0, n = 0; k < 16; k++)
        if (mask >> k & 1) {
            r[k] = k == 15 ? values[n] & ~1u : values[n];
            n++;
        }
    return 0;
}
/* The instruction at `pc`, with r[15] on the next one. Returns 0, or why Python has to do it; then nothing changed. */
static int execute(pv_arm *a, const pv_insn *i, uint32_t pc, int in_it)
{
    uint32_t *r = a->r;

    switch (i->op) {
    case OP_DP_IMM: {
        uint32_t y = (uint32_t)i->imm, x = i->rn == 15 ? pc + 4 : r[i->rn & 15];
        data_processing(a, i, i->rm, x, y, i->ra ? y >> 31 : a->c, i->s == 2 || (i->s == 1 && !in_it));
        return 0;
    }
    case OP_DP_REG: {
        uint32_t x = i->rn == 15 ? pc + 4 : r[i->rn & 15], y = i->rm == 15 ? pc + 4 : r[i->rm & 15], carry = a->c;
        int kind = i->ra >> 4;
        if (kind == RRX) {
            carry = y & 1;
            y = (uint32_t)(a->c != 0) << 31 | y >> 1;
        } else {
            y = shift(y, kind, (uint32_t)i->imm, &carry);
        }
        data_processing(a, i, i->ra & 15, x, y, carry, i->s == 2 || (i->s == 1 && !in_it));
        return 0;
    }
    case OP_SHIFT_REG: {
        uint32_t carry = a->c, value = shift(r[i->rn & 15], i->ra, r[i->rm & 15] & 0xFF, &carry);
        if (i->s == 2 || (i->s == 1 && !in_it)) {
            set_nz(a, value);
            a->c = carry;
        }
        r[i->rd & 15] = value;
        return 0;
    }
    case OP_MUL16: {
        uint32_t value = r[i->rd & 15] * r[i->rm & 15];
        if (!in_it)
            set_nz(a, value);
        r[i->rd & 15] = value;
        return 0;
    }
    case OP_B:
        r[15] = pc + 4 + (uint32_t)i->imm;
        return 0;
    case OP_BCOND:
        if (condition(a, i->ra)) {
            r[15] = pc + 4 + (uint32_t)i->imm;
            a->cycles++;
        }
        return 0;
    case OP_CBZ:
        if ((r[i->rd & 15] != 0) == (i->ra != 0)) {
            r[15] = pc + 4 + (uint32_t)i->imm;
            a->cycles++;
        }
        return 0;
    case OP_BL:
        r[14] = (pc + 4) | 1;
        r[15] = pc + 4 + (uint32_t)i->imm;
        return 0;
    case OP_BX: {
        uint32_t target = i->rm == 15 ? pc + 4 : r[i->rm & 15];
        if (target >= RETURNS || !(target & 1))
            return PV_BAIL;
        if (i->s)
            r[14] = (pc + 2) | 1;
        r[15] = target & ~1u;
        return 0;
    }
    case OP_TB: {
        uint32_t base = i->rn == 15 ? pc + 4 : r[i->rn & 15], size = 1u + i->ra;
        const uint8_t *from = readable(a, base + (r[i->rm & 15] << i->ra), size);
        if (!from)
            return PV_BAIL;
        r[15] = pc + 4 + 2 * pv_load(from, size);
        return 0;
    }
    case OP_LDR: {
        unsigned size = i->s & 7;
        uint32_t base = i->ra == AT_LITERAL ? (pc + 4) & ~3u : r[i->rn & 15], address, value;
        const uint8_t *from;
        address = i->ra == AT_REG ? base + (r[i->rm & 15] << i->imm)
                  : i->ra == AT_POST ? base : base + (uint32_t)i->imm;
        from = readable(a, address, size);
        if (from) {
            value = pv_load(from, size);
        } else if (a->ready) {
            value = a->value;
        } else {
            if (i->rd == 15)
                return PV_BAIL;
            a->address = address;
            a->size_of_access = size;
            return PV_LOAD;
        }
        if (i->s & 8)
            value = (uint32_t)sext(value, 8 * size);
        if (i->rd == 15 && (value >= RETURNS || !(value & 1)))
            return PV_BAIL;
        if (i->ra == AT_PRE || i->ra == AT_POST)
            r[i->rn & 15] = base + (uint32_t)i->imm;
        r[i->rd & 15] = i->rd == 15 ? value & ~1u : value;
        return 0;
    }
    case OP_STR: {
        unsigned size = i->s & 7;
        uint32_t base = r[i->rn & 15], address;
        uint8_t *to;
        address = i->ra == AT_REG ? base + (r[i->rm & 15] << i->imm)
                  : i->ra == AT_POST ? base : base + (uint32_t)i->imm;
        to = writable(a, address, size);
        if (to) {
            put(a, to, r[i->rd & 15], size);
        } else if (!a->ready) {
            if ((address & ~3u) == RESET_CONTROL)          /* a reset changes everything */
                return PV_BAIL;
            a->address = address;
            a->size_of_access = size;
            a->value = r[i->rd & 15];
            return PV_STORE;
        }
        if (i->ra == AT_PRE || i->ra == AT_POST)
            r[i->rn & 15] = base + (uint32_t)i->imm;
        return 0;
    }
    case OP_LDM:
        return load_multiple(a, i);
    case OP_STM: {
        uint32_t mask = (uint32_t)i->imm & 0x7FFF, bytes = 4 * count_bits(mask), base = r[i->rn & 15];
        uint32_t address = i->ra ? base - bytes : base;
        unsigned k, n;
        for (n = 0; n < bytes / 4; n++)
            if (!writable(a, address + 4 * n, 4))
                return PV_BAIL;
        for (k = 0, n = 0; k < 15; k++)
            if (mask >> k & 1) {
                put(a, writable(a, address + 4 * n, 4), r[k], 4);
                n++;
            }
        if (i->s)
            r[i->rn & 15] = i->ra ? base - bytes : base + bytes;
        return 0;
    }
    case OP_LDRD:
    case OP_STRD: {
        uint32_t base = i->rn == 15 ? (pc + 4) & ~3u : r[i->rn & 15];
        uint32_t address = i->ra ? base + (uint32_t)i->imm : base;
        if (i->op == OP_LDRD) {
            const uint8_t *first = readable(a, address, 4), *second = readable(a, address + 4, 4);
            uint32_t low, high;
            if (!first || !second)
                return PV_BAIL;
            low = pv_load(first, 4);
            high = pv_load(second, 4);
            r[i->rd & 15] = low;
            r[i->rm & 15] = high;
        } else {
            uint8_t *first = writable(a, address, 4), *second = writable(a, address + 4, 4);
            if (!first || !second)
                return PV_BAIL;
            put(a, first, r[i->rd & 15], 4);
            put(a, second, r[i->rm & 15], 4);
        }
        if (i->s)
            r[i->rn & 15] = base + (uint32_t)i->imm;
        return 0;
    }
    case OP_LDREX: {
        uint32_t address = r[i->rn & 15] + (uint32_t)i->imm;
        const uint8_t *from = readable(a, address, i->s);
        if (!from)
            return PV_BAIL;
        a->monitor = address;
        r[i->rd & 15] = pv_load(from, i->s);
        return 0;
    }
    case OP_STREX: {
        uint32_t address = r[i->rn & 15] + (uint32_t)i->imm;
        int ok = a->monitor == (int64_t)address;
        if (ok) {
            uint8_t *to = writable(a, address, i->s);
            if (!to)
                return PV_BAIL;
            put(a, to, r[i->rd & 15], i->s);
        }
        a->monitor = -1;
        r[i->rm & 15] = !ok;
        return 0;
    }
    case OP_CLREX:
        a->monitor = -1;
        return 0;
    case OP_ADR:
        r[i->rd & 15] = (i->rn == 15 ? (pc + 4) & ~3u : r[13]) + (uint32_t)i->imm;
        return 0;
    case OP_ADD_SP:
        r[13] += (uint32_t)i->imm;
        return 0;
    case OP_EXTEND: {
        unsigned bits = i->s & 63, rotation = i->ra;
        uint32_t x = r[i->rm & 15], value;
        if (rotation)
            x = x >> rotation | x << (32 - rotation);
        value = x & ((1u << bits) - 1);
        if (i->s & 64)
            value = (uint32_t)sext(value, bits);
        r[i->rd & 15] = i->rn == 15 ? value : r[i->rn & 15] + value;
        return 0;
    }
    case OP_REV: {
        uint32_t x = r[i->rm & 15], value = 0;
        unsigned k;
        if (i->ra == 0)
            value = x << 24 | (x << 8 & 0x00FF0000) | (x >> 8 & 0x0000FF00) | x >> 24;
        else if (i->ra == 1)
            value = (x & 0x00FF00FF) << 8 | (x >> 8 & 0x00FF00FF);
        else if (i->ra == 2)
            for (k = 0; k < 32; k++)
                value |= (x >> k & 1) << (31 - k);
        else
            value = (uint32_t)sext((x & 0xFF) << 8 | (x >> 8 & 0xFF), 16);
        r[i->rd & 15] = value;
        return 0;
    }
    case OP_CLZ: {
        uint32_t x = r[i->rm & 15], count = 32;
        for (; x; x >>= 1)
            count--;
        r[i->rd & 15] = count;
        return 0;
    }
    case OP_IT:
        a->it = (uint32_t)i->imm;
        return 0;
    case OP_NOP:
        return 0;
    case OP_PKH: {
        uint32_t unused = 0, x = shift(r[i->rm & 15], i->ra ? ASR : LSL, (uint32_t)i->imm, &unused), y = r[i->rn & 15];
        r[i->rd & 15] = i->ra ? (y & 0xFFFF0000) | (x & 0xFFFF) : (x & 0xFFFF0000) | (y & 0xFFFF);
        return 0;
    }
    case OP_ADD_WIDE:
        set_reg(a, i->rd, (i->rn == 15 ? (pc + 4) & ~3u : r[i->rn & 15]) + (uint32_t)i->imm);
        return 0;
    case OP_MOVW:
        r[i->rd & 15] = (uint32_t)i->imm;
        return 0;
    case OP_MOVT:
        r[i->rd & 15] = (r[i->rd & 15] & 0xFFFF) | (uint32_t)i->imm << 16;
        return 0;
    case OP_SAT: {
        uint32_t unused = 0, x = shift(r[i->rn & 15], i->ra, i->rm, &unused);
        int64_t high = ((int64_t)1 << (i->imm & 31)) - 1, low = i->s ? -((int64_t)1 << (i->imm & 31)) : 0;
        int64_t value = (int32_t)x, clipped = value < low ? low : value > high ? high : value;
        if (clipped != value)
            a->q = 1;
        r[i->rd & 15] = (uint32_t)clipped;
        return 0;
    }
    case OP_BFX: {
        unsigned width = (unsigned)i->imm;
        uint32_t value = r[i->rn & 15] >> (i->rm & 31) & (width >= 32 ? 0xFFFFFFFFu : (1u << width) - 1);
        r[i->rd & 15] = i->s ? (uint32_t)sext(value, width > 32 ? 32 : width) : value;
        return 0;
    }
    case OP_BFI: {
        uint32_t mask = (uint32_t)i->imm, source = i->rn == 15 ? 0 : r[i->rn & 15] << (i->rm & 31);
        r[i->rd & 15] = (r[i->rd & 15] & ~mask) | (source & mask);
        return 0;
    }
    case OP_MLA: {
        uint32_t product = r[i->rn & 15] * r[i->rm & 15];
        r[i->rd & 15] = i->s ? r[i->ra & 15] - product : product + (i->ra == 15 ? 0 : r[i->ra & 15]);
        return 0;
    }
    case OP_SMMUL: {
        uint64_t total = (uint64_t)((int64_t)(int32_t)r[i->rn & 15] * (int32_t)r[i->rm & 15]);
        if (i->ra != 15)
            total += (uint64_t)r[i->ra & 15] << 32;
        if (i->s)
            total += 0x80000000u;
        r[i->rd & 15] = (uint32_t)(total >> 32);
        return 0;
    }
    case OP_DIV: {
        uint32_t x = r[i->rn & 15], y = r[i->rm & 15];
        r[i->rd & 15] = !y ? 0 : i->s ? (uint32_t)((int64_t)(int32_t)x / (int32_t)y) : x / y;
        return 0;
    }
    case OP_MULL: {
        uint32_t x = r[i->rn & 15], y = r[i->rm & 15];
        uint64_t total = i->s & 1 ? (uint64_t)((int64_t)(int32_t)x * (int32_t)y) : (uint64_t)x * y;
        if (i->s & 4)
            total += (uint64_t)r[i->ra & 15] + r[i->rd & 15];
        else if (i->s & 2)
            total += (uint64_t)r[i->rd & 15] << 32 | r[i->ra & 15];
        r[i->ra & 15] = (uint32_t)total;
        r[i->rd & 15] = (uint32_t)(total >> 32);
        return 0;
    }
    case OP_PARALLEL:
        r[i->rd & 15] = parallel(a, i->ra, i->s & 3, i->s >= 4, r[i->rn & 15], r[i->rm & 15]);
        return 0;
    case OP_QADD: {
        int64_t y = (int32_t)r[i->rn & 15], x = (int32_t)r[i->rm & 15];
        if (i->s & 1)
            y = saturate(a, 2 * y, 32);
        r[i->rd & 15] = (uint32_t)saturate(a, i->s & 2 ? x - y : x + y, 32);
        return 0;
    }
    case OP_SEL: {
        uint32_t mask = 0;
        unsigned k;
        for (k = 0; k < 4; k++)
            if (a->ge >> k & 1)
                mask |= 0xFFu << 8 * k;
        r[i->rd & 15] = (r[i->rn & 15] & mask) | (r[i->rm & 15] & ~mask);
        return 0;
    }
    case OP_XT16: {
        uint32_t x = r[i->rm & 15], base = i->rn == 15 ? 0 : r[i->rn & 15], low, high;
        if (i->ra)
            x = x >> i->ra | x << (32 - i->ra);
        low = x & 0xFF;
        high = x >> 16 & 0xFF;
        if (i->s) {
            low = (uint32_t)sext(low, 8);
            high = (uint32_t)sext(high, 8);
        }
        r[i->rd & 15] = ((base >> 16) + high) << 16 | (((base & 0xFFFF) + low) & 0xFFFF);
        return 0;
    }
    case OP_SAT16: {
        int32_t high = (1 << i->ra) - 1, low = i->s ? -(1 << i->ra) : 0;
        uint32_t out = 0;
        unsigned k;
        for (k = 0; k < 2; k++) {
            int32_t value = half(r[i->rn & 15], k), clipped = value < low ? low : value > high ? high : value;
            if (clipped != value)
                a->q = 1;
            out |= ((uint32_t)clipped & 0xFFFF) << 16 * k;
        }
        r[i->rd & 15] = out;
        return 0;
    }
    case OP_SMULXY:
    case OP_SMULWY:
    case OP_SMUAD: {
        uint32_t x = r[i->rn & 15], y = r[i->rm & 15];
        int64_t total;
        if (i->op == OP_SMULXY) {
            total = (int64_t)half(x, i->s >> 1) * half(y, i->s & 1);
        } else if (i->op == OP_SMULWY) {
            total = floor_shift((int64_t)(int32_t)x * half(y, i->s & 1), 16);
        } else {
            int64_t first = (int64_t)half(x, 0) * half(y, i->s & 1), second = (int64_t)half(x, 1) * half(y, !(i->s & 1));
            total = first + (i->s & 2 ? -second : second);
        }
        if (i->ra != 15)
            total += (int32_t)r[i->ra & 15];
        if (total < INT32_MIN || total > INT32_MAX)
            a->q = 1;
        r[i->rd & 15] = (uint32_t)total;
        return 0;
    }
    case OP_SMMLS: {
        uint64_t total = ((uint64_t)r[i->ra & 15] << 32)
                         - (uint64_t)((int64_t)(int32_t)r[i->rn & 15] * (int32_t)r[i->rm & 15]);
        if (i->s)
            total += 0x80000000u;
        r[i->rd & 15] = (uint32_t)(total >> 32);
        return 0;
    }
    case OP_USAD8: {
        uint32_t x = r[i->rn & 15], y = r[i->rm & 15], total = i->ra == 15 ? 0 : r[i->ra & 15];
        unsigned k;
        for (k = 0; k < 32; k += 8) {
            int32_t difference = (int32_t)(x >> k & 0xFF) - (int32_t)(y >> k & 0xFF);
            total += (uint32_t)(difference < 0 ? -difference : difference);
        }
        r[i->rd & 15] = total;
        return 0;
    }
    case OP_SMLALXY:
    case OP_SMLALD: {
        uint32_t x = r[i->rn & 15], y = r[i->rm & 15];
        uint64_t total = (uint64_t)r[i->rd & 15] << 32 | r[i->ra & 15];
        int64_t product;
        if (i->op == OP_SMLALXY) {
            product = (int64_t)half(x, i->s >> 1 & 1) * half(y, i->s & 1);
        } else {
            int64_t first = (int64_t)half(x, 0) * half(y, i->s & 1), second = (int64_t)half(x, 1) * half(y, !(i->s & 1));
            product = first + (i->s & 16 ? -second : second);
        }
        total += (uint64_t)product;
        r[i->ra & 15] = (uint32_t)total;
        r[i->rd & 15] = (uint32_t)(total >> 32);
        return 0;
    }
    default:
        break;
    }
    if (i->op < OP_FIRST_FPU)
        return PV_BAIL;

    /* floating point; the loads and stores first, because they can still hand back */
    switch (i->op) {
    case OP_VLDR:
    case OP_VSTR:
    case OP_VLDM:
    case OP_VSTM: {
        unsigned words = i->rm, first = i->rd, k;
        int store = i->op == OP_VSTR || i->op == OP_VSTM, list = i->op == OP_VLDM || i->op == OP_VSTM;
        uint32_t base = i->rn == 15 ? (pc + 4) & ~3u : r[i->rn & 15], address;
        if (words > 32 || first + words > 32)
            return PV_BAIL;
        address = list ? (i->ra & 1 ? base - (uint32_t)i->imm : base) : base + (uint32_t)i->imm;
        for (k = 0; k < words; k++)
            if (store ? !writable(a, address + 4 * k, 4) : !readable(a, address + 4 * k, 4))
                return PV_BAIL;
        for (k = 0; k < words; k++) {
            if (store)
                put(a, writable(a, address + 4 * k, 4), a->s[first + k], 4);
            else
                set_s(a, first + k, pv_load(readable(a, address + 4 * k, 4), 4));
        }
        if (list && (i->ra & 2))
            r[i->rn & 15] = i->ra & 1 ? address : address + (uint32_t)i->imm;
        break;
    }
    case OP_VMOV_TO_S:
        set_s(a, i->rn, r[i->rd & 15]);
        break;
    case OP_VMOV_FROM_S:
        r[i->rd & 15] = a->s[i->rn & 31];
        break;
    case OP_VMSR:
        a->fpscr = r[i->rd & 15] & 0xF7C0009Fu;
        break;
    case OP_VMRS:
        if (i->rd == 15) {
            a->n = a->fpscr >> 31 & 1;
            a->z = a->fpscr >> 30 & 1;
            a->c = a->fpscr >> 29 & 1;
            a->v = a->fpscr >> 28 & 1;
        } else {
            r[i->rd & 15] = a->fpscr;
        }
        break;
    case OP_VBIN: {
        uint32_t x = a->s[i->rn & 31], y = a->s[i->rm & 31];
        uint32_t value = i->ra == 0 ? fp_mul(a, x, y) : i->ra == 1 ? fp_add(a, x, y) : i->ra == 2 ? fp_sub(a, x, y)
                         : i->ra == 3 ? fp_div(a, x, y) : fp_mul(a, x, y) ^ SIGN;
        set_s(a, i->rd, value);
        break;
    }
    case OP_VMLA: {                                     /* rounds twice */
        uint32_t product = fp_mul(a, a->s[i->rn & 31], a->s[i->rm & 31]) ^ (i->ra & 2 ? SIGN : 0);
        set_s(a, i->rd, fp_add(a, a->s[i->rd & 31] ^ (i->ra & 1 ? SIGN : 0), product));
        break;
    }
    case OP_VFMA:
        set_s(a, i->rd, fp_fused(a, a->s[i->rd & 31] ^ (i->ra & 1 ? SIGN : 0), a->s[i->rn & 31] ^ (i->ra & 2 ? SIGN : 0),
                                 a->s[i->rm & 31]));
        break;
    case OP_VIMM:
        set_s(a, i->rd, (uint32_t)i->imm);
        break;
    case OP_VUNARY: {
        uint32_t x = a->s[i->rm & 31];
        set_s(a, i->rd, i->ra == 0 ? x : i->ra == 1 ? x & 0x7FFFFFFF : i->ra == 2 ? x ^ SIGN : fp_sqrt(a, x));
        break;
    }
    case OP_VITOF: {
        uint32_t x = a->s[i->rm & 31];
        set_s(a, i->rd, round_single(a, i->ra ? (double)(int32_t)x : (double)x));
        break;
    }
    case OP_VFTOI:
        set_s(a, i->rd, fp_to_integer(a, a->s[i->rm & 31], i->ra & 1, i->ra >> 1));
        break;
    case OP_VCMP:
        fp_compare(a, a->s[i->rd & 31], i->ra & 1 ? 0 : a->s[i->rm & 31], i->ra >> 1);
        break;
    case OP_VTWO: {
        unsigned first = i->rm;
        if (first > 30)
            return PV_BAIL;
        if (i->ra) {
            r[i->rd & 15] = a->s[first];
            r[i->rn & 15] = a->s[first + 1];
        } else {
            set_s(a, first, r[i->rd & 15]);
            set_s(a, first + 1, r[i->rn & 15]);
        }
        break;
    }
    default:
        return PV_BAIL;
    }
    if (a->fpccr >> 31)                                 /* the first use marks the context */
        a->control |= 4;
    return 0;
}

/* ------------------------------------------------------------------------------------- repetitions */

static void state_of(const pv_arm *a, uint32_t *out)
{
    memcpy(out, a->r, 15 * sizeof *out);
    out[15] = (a->n != 0) | (a->z != 0) << 1 | (a->c != 0) << 2 | (a->v != 0) << 3 | (a->q != 0) << 4 | a->ge << 8;
    out[16] = a->control;
    out[17] = a->fpscr;
    out[18] = (uint32_t)a->monitor;
    out[19] = a->monitor < 0;
}

/* At the target of a jump backwards: a state that repeats itself without a change of memory or of a
 * peripheral repeats until the limit, so whole periods can be left out. */
static void repetition(pv_arm *a)
{
    uint32_t now[20], pc = a->r[15];

    /* the registers first: a loop that counts differs there, and that costs little to see */
    if (pc == a->mark_pc && a->changes == a->mark_changes && !memcmp(a->r, a->snapshot, 15 * sizeof *a->r)) {
        state_of(a, now);
        if (!memcmp(now, a->snapshot, sizeof now)) {
            int64_t period = a->cycles - a->mark_cycle;
            if (period > 0 && a->cycles < a->limit)
                a->cycles += (a->limit - 1 - a->cycles) / period * period;
            a->mark_pc = 1;
            return;
        }
    }
    if (++a->count >= a->take) {                        /* look somewhere else now and then */
        a->count = 0;
        a->take = a->take < TAKE_LIMIT ? a->take * 2 : 1;
        a->mark_pc = pc;
        a->mark_cycle = a->cycles;
        a->mark_changes = a->changes;
        state_of(a, a->snapshot);
    }
}

PV_API size_t pv_arm_size(void)
{
    return sizeof(pv_arm);
}

PV_API size_t pv_arm_entry_size(void)
{
    return sizeof(pv_insn);
}

PV_API int pv_arm_run(pv_arm *a)
{
    if (a->flash_len < 8 || a->sram_len < 8 || (a->ccm_len && a->ccm_len < 8))
        return PV_BAIL;
    if (a->fresh) {
        a->fresh = 0;
        a->mark_pc = 1;                                 /* an address that no instruction has */
        a->take = 1;
        a->count = 0;
    }
    for (;;) {
        uint32_t pc = a->r[15], off, it;
        pv_insn local;
        const pv_insn *i;
        int why;

        if (a->cycles >= a->limit && !a->ready)
            return PV_LIMIT;
        off = pc - FLASH;
        if (off >= a->flash_len)
            off = pc;
        if ((pc & 1) || off > a->flash_len - 2)
            return PV_BAIL;
        if (a->marks && (a->marks[off >> 4] >> (off >> 1 & 7) & 1) && (int64_t)pc != a->skip && !a->ready)
            return PV_BREAK;
        if (off >> 1 < a->cache_len) {
            pv_insn *entry = a->cache + (off >> 1);
            if (entry->op == OP_UNKNOWN)
                decode(a, off, entry);
            i = entry;
        } else {
            decode(a, off, &local);
            i = &local;
        }
        if (i->op == OP_PYTHON || (i->op >= OP_FIRST_FPU && !a->fpu_on))
            return PV_BAIL;
        it = a->it;
        a->r[15] = pc + i->size;
        if (it) {
            a->it = it & 7 ? (it & 0xE0) | (it << 1 & 0x1F) : 0;
            if (condition(a, it >> 4)) {
                why = execute(a, i, pc, 1);
                if (why) {
                    a->next = a->r[15];
                    a->r[15] = pc;
                    a->it = it;
                    return why;
                }
                a->cycles += i->cost;
            } else {
                a->cycles++;
            }
        } else {
            why = execute(a, i, pc, 0);
            if (why) {
                a->next = a->r[15];
                a->r[15] = pc;
                return why;
            }
            a->cycles += i->cost;
        }
        a->ready = 0;
        if ((int64_t)pc == a->skip)
            a->skip = -1;
        if (a->r[15] <= pc && !a->it)
            repetition(a);
    }
}
