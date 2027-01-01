/* The registers that the DMA programs use, from RM0008 (F103, -DF1) and RM0090 (F405, -DF4).
 * The two DMA controllers differ; `dma_start` and friends hide that the way a driver library does. */
#include <stdint.h>
#define REG(a) (*(volatile uint32_t *)(a))

#ifdef F1
#define RCC 0x40021000u
#define GPIOA 0x40010800u
#define GPIOB 0x40010C00u
#define GPIOB_BSRR REG(GPIOB + 0x10)
#define USART1 0x40013800u
#define ADC1 0x40012400u
#else
#define RCC 0x40023800u
#define GPIOA 0x40020000u
#define GPIOB 0x40020400u
#define GPIOB_BSRR REG(GPIOB + 0x18)
#define USART1 0x40011000u
#define ADC1 0x40012000u
#endif
#define USART1_SR REG(USART1)
#define USART1_DR REG(USART1 + 0x04)
#define USART1_BRR REG(USART1 + 0x08)
#define USART1_CR1 REG(USART1 + 0x0C)
#define USART1_CR3 REG(USART1 + 0x14)
#define SPI1_CR1 REG(0x40013000u)
#define SPI1_CR2 REG(0x40013004u)
#define SPI1_SR REG(0x40013008u)
#define SPI1_DR REG(0x4001300Cu)
#define I2C1_CR1 REG(0x40005400u)
#define I2C1_CR2 REG(0x40005404u)
#define I2C1_DR REG(0x40005410u)
#define I2C1_SR1 REG(0x40005414u)
#define I2C1_SR2 REG(0x40005418u)
#define I2C1_CCR REG(0x4000541Cu)
#define I2C1_TRISE REG(0x40005420u)
#define ADC1_SR REG(ADC1)
#define ADC1_CR1 REG(ADC1 + 0x04)
#define ADC1_CR2 REG(ADC1 + 0x08)
#define ADC1_SMPR2 REG(ADC1 + 0x10)
#define ADC1_SQR1 REG(ADC1 + 0x2C)
#define ADC1_SQR3 REG(ADC1 + 0x34)
#define ADC1_DR REG(ADC1 + 0x4C)
#define NVIC_ISER(n) REG(0xE000E100u + 4 * (n))

static void nvic(int irq) { NVIC_ISER(irq / 32) = 1u << (irq % 32); }

/* ------------------------------------------------------------------------------------------------ DMA */
enum { DMA_FROM_MEMORY = 1, DMA_MINC = 2, DMA_CIRC = 4, DMA_HALF = 8, DMA_WORD = 16, DMA_TO_MEMORY_COPY = 32 };
enum { DMA_TCIE = 1, DMA_HTIE = 2, DMA_TEIE = 4 };
enum { FLAG_TC = 1, FLAG_HT = 2, FLAG_TE = 4 };

#ifdef F1
typedef struct { int channel, irq; } dma_t;
#define DMA1 0x40020000u
static void dma_clear(const dma_t *d, uint32_t flags) {
    uint32_t bits = (flags & FLAG_TC ? 2 : 0) | (flags & FLAG_HT ? 4 : 0) | (flags & FLAG_TE ? 8 : 0);
    REG(DMA1 + 4) = bits << 4 * (d->channel - 1);
}
static uint32_t dma_flags(const dma_t *d) {
    uint32_t bits = REG(DMA1) >> 4 * (d->channel - 1);
    return (bits & 2 ? FLAG_TC : 0) | (bits & 4 ? FLAG_HT : 0) | (bits & 8 ? FLAG_TE : 0);
}
static uint32_t dma_left(const dma_t *d) { return REG(DMA1 + 0x0C + 20 * (d->channel - 1)); }
static void dma_start(const dma_t *d, volatile uint32_t *peripheral, const void *memory, int n, int mode, int interrupts) {
    uint32_t base = DMA1 + 8 + 20 * (d->channel - 1);
    uint32_t size = mode & DMA_WORD ? 2 : mode & DMA_HALF ? 1 : 0;
    REG(base) &= ~1u;
    uint32_t cr = size << 8 | size << 10 | (mode & DMA_MINC ? 1u << 7 : 0) | (mode & DMA_CIRC ? 1u << 5 : 0)
        | (mode & DMA_FROM_MEMORY ? 1u << 4 : 0) | (mode & DMA_TO_MEMORY_COPY ? 1u << 14 | 1u << 6 : 0);
    REG(base) = cr;
    REG(base + 4) = (uint32_t)n;
    REG(base + 8) = (uint32_t)peripheral;
    REG(base + 12) = (uint32_t)memory;
    dma_clear(d, FLAG_TC | FLAG_HT | FLAG_TE);
    REG(base) |= (interrupts & DMA_TCIE ? 2 : 0) | (interrupts & DMA_HTIE ? 4 : 0) | (interrupts & DMA_TEIE ? 8 : 0);
    if (interrupts) nvic(d->irq);
    REG(base) |= 1;
}
static const dma_t adc_dma = {1, 11}, wave_dma = {2, 12}, spi_dma = {3, 13}, tx_dma = {4, 14}, rx_dma = {5, 15},
    i2ctx_dma = {6, 16}, i2crx_dma = {7, 17};
#define ADC_DMA_IRQHandler DMA1_Channel1_IRQHandler
#define SPI_DMA_IRQHandler DMA1_Channel3_IRQHandler
#define TX_DMA_IRQHandler DMA1_Channel4_IRQHandler
#define RX_DMA_IRQHandler DMA1_Channel5_IRQHandler
#define I2CTX_DMA_IRQHandler DMA1_Channel6_IRQHandler
#define I2CRX_DMA_IRQHandler DMA1_Channel7_IRQHandler
#define REPORT 40
#else
typedef struct { uint32_t base; int stream, channel, irq; } dma_t;
#define DMA1 0x40026000u
#define DMA2 0x40026400u
static const int dma_shift[4] = {0, 6, 16, 22};
static void dma_clear(const dma_t *d, uint32_t flags) {
    uint32_t bits = (flags & FLAG_TC ? 32 : 0) | (flags & FLAG_HT ? 16 : 0) | (flags & FLAG_TE ? 8 : 0) | 5;
    REG(d->base + (d->stream < 4 ? 8 : 12)) = bits << dma_shift[d->stream & 3];
}
static uint32_t dma_flags(const dma_t *d) {
    uint32_t bits = REG(d->base + (d->stream < 4 ? 0 : 4)) >> dma_shift[d->stream & 3];
    return (bits & 32 ? FLAG_TC : 0) | (bits & 16 ? FLAG_HT : 0) | (bits & 8 ? FLAG_TE : 0);
}
static uint32_t dma_left(const dma_t *d) { return REG(d->base + 0x14 + 0x18 * d->stream); }
static void dma_start(const dma_t *d, volatile uint32_t *peripheral, const void *memory, int n, int mode, int interrupts) {
    uint32_t base = d->base + 0x10 + 0x18 * d->stream;
    uint32_t size = mode & DMA_WORD ? 2 : mode & DMA_HALF ? 1 : 0;
    REG(base) &= ~1u;
    while (REG(base) & 1) { }
    uint32_t cr = (uint32_t)d->channel << 25 | size << 11 | size << 13 | (mode & DMA_MINC ? 1u << 10 : 0)
        | (mode & DMA_CIRC ? 1u << 8 : 0) | (mode & DMA_FROM_MEMORY ? 1u << 6 : 0) | (mode & DMA_TO_MEMORY_COPY ? 2u << 6 | 1u << 9 : 0);
    REG(base) = cr;
    REG(base + 4) = (uint32_t)n;
    REG(base + 8) = (uint32_t)peripheral;
    REG(base + 12) = (uint32_t)memory;
    dma_clear(d, FLAG_TC | FLAG_HT | FLAG_TE);
    REG(base) |= (interrupts & DMA_TCIE ? 16 : 0) | (interrupts & DMA_HTIE ? 8 : 0) | (interrupts & DMA_TEIE ? 4 : 0);
    if (interrupts) nvic(d->irq);
    REG(base) |= 1;
}
static const dma_t adc_dma = {DMA2, 0, 0, 56}, rx_dma = {DMA2, 2, 4, 58}, spi_dma = {DMA2, 3, 3, 59}, tx_dma = {DMA2, 7, 4, 70},
    wave_dma = {DMA2, 5, 6, 68}, i2ctx_dma = {DMA1, 6, 1, 17}, i2crx_dma = {DMA1, 0, 1, 11};
#define ADC_DMA_IRQHandler DMA2_Stream0_IRQHandler
#define RX_DMA_IRQHandler DMA2_Stream2_IRQHandler
#define SPI_DMA_IRQHandler DMA2_Stream3_IRQHandler
#define TX_DMA_IRQHandler DMA2_Stream7_IRQHandler
#define I2CTX_DMA_IRQHandler DMA1_Stream6_IRQHandler
#define I2CRX_DMA_IRQHandler DMA1_Stream0_IRQHandler
#define REPORT 40
#endif

/* ------------------------------------------------------------------------------------------------ the board */
#ifdef F1
static void cs_low(void) { REG(GPIOA + 0x10) = 1u << 20; }
static void cs_high(void) { REG(GPIOA + 0x10) = 1u << 4; }
static void board_init(void) {
    REG(RCC + 0x14) |= 1;                       /* DMA1 */
    REG(RCC + 0x18) |= 1u << 0 | 1u << 2 | 1u << 3 | 1u << 9 | 1u << 12 | 1u << 14;
    REG(RCC + 0x1C) |= 1u << 0 | 1u << 21;      /* TIM2, I2C1 */
    /* PA0, PA1 analog; PA4 output; PA5, PA7 alternate push-pull; PA9 alternate, PA10 input */
    REG(GPIOA) = 0xB4B24400u;
    REG(GPIOA + 4) = 0x444444B4u;
    REG(GPIOB) = 0xFF444443u;                   /* PB0 output, PB6 and PB7 alternate open drain */
    cs_high();
    USART1_BRR = 69;                            /* 8 MHz / 115200 */
    USART1_CR1 = 0x200C;
    SPI1_CR1 = 0x0B4C;                          /* master, software NSS, 16 bits, PCLK / 4 */
    I2C1_CR2 = 8; I2C1_CCR = 40; I2C1_TRISE = 9;
    nvic(31); nvic(32); nvic(37);
    I2C1_CR1 = 1;
    ADC1_CR1 = 0x100;                           /* SCAN */
    ADC1_SQR1 = 1u << 20; ADC1_SQR3 = 0 | 1u << 5;
    ADC1_SMPR2 = 5 | 5u << 3;                   /* 55.5 cycles */
    ADC1_CR2 = 1u | 7u << 17 | 1u << 20 | 2;    /* ADON, software trigger, continuous */
    ADC1_CR2 |= 1u << 3;
    while (ADC1_CR2 & 1u << 3) { }
    ADC1_CR2 |= 1u << 2;
    while (ADC1_CR2 & 1u << 2) { }
}
static void adc_start(void) {
    ADC1_CR2 |= 1u << 8;                        /* DMA */
    ADC1_CR2 |= 1u << 22 | 1u << 20;            /* SWSTART */
}
static void timer_start(void) {                 /* TIM2 update at 2 kHz: 1 kHz on PB0 */
    REG(0x40000000u + 0x28) = 7;
    REG(0x40000000u + 0x2C) = 499;
    REG(0x40000000u + 0x14) = 1;
    REG(0x40000000u + 0x10) = 0;
    REG(0x40000000u + 0x0C) = 1u << 8;          /* UDE */
    REG(0x40000000u) = 1;
}
#else
static void cs_low(void) { REG(GPIOA + 0x18) = 1u << 20; }
static void cs_high(void) { REG(GPIOA + 0x18) = 1u << 4; }
static void board_init(void) {
    REG(RCC + 0x30) |= 3u | 3u << 21;           /* GPIOA, GPIOB, DMA1, DMA2 */
    REG(RCC + 0x40) |= 1u << 21;                /* I2C1 */
    REG(RCC + 0x44) |= 1u << 0 | 1u << 4 | 1u << 8 | 1u << 12;  /* TIM1, USART1, ADC1, SPI1 */
    REG(GPIOA + 0x24) = 0x00000770u;            /* PA9, PA10: AF7 */
    REG(GPIOA + 0x20) = 0x50500000u;            /* PA5, PA7: AF5 */
    REG(GPIOA) = 0xA8000000u | 3u | 3u << 2 | 1u << 8 | 2u << 10 | 2u << 14 | 2u << 18 | 2u << 20;
    REG(GPIOB + 0x20) = 0x44000000u;
    REG(GPIOB + 0x04) = 0xC0;
    REG(GPIOB) = 0x280u | 1u | 2u << 12 | 2u << 14;
    cs_high();
    USART1_BRR = 139;                           /* 16 MHz / 115200 */
    USART1_CR1 = 0x200C;
    SPI1_CR1 = 0x0B4C;
    I2C1_CR2 = 16; I2C1_CCR = 80; I2C1_TRISE = 17;
    nvic(31); nvic(32); nvic(37);
    I2C1_CR1 = 1;
    ADC1_CR1 = 0x100;
    ADC1_SQR1 = 1u << 20; ADC1_SQR3 = 0 | 1u << 5;
    ADC1_SMPR2 = 4 | 4u << 3;                   /* 84 cycles */
    ADC1_CR2 = 1u | 2;                          /* ADON, continuous */
}
static void adc_start(void) {
    ADC1_CR2 |= 1u << 8 | 1u << 9;              /* DMA, DDS: ask on after each round */
    ADC1_CR2 |= 1u << 30;                       /* SWSTART */
}
static void timer_start(void) {                 /* TIM1 update at 2 kHz */
    REG(0x40010000u + 0x28) = 15;
    REG(0x40010000u + 0x2C) = 499;
    REG(0x40010000u + 0x14) = 1;
    REG(0x40010000u + 0x10) = 0;
    REG(0x40010000u + 0x0C) = 1u << 8;
    REG(0x40010000u) = 1;
}
#endif

/* ------------------------------------------------------------------------------------------------ start-up */
extern uint32_t _estack, _sidata, _sdata, _edata, _sbss, _ebss;
int main(void);
void Reset_Handler(void) {
    for (uint32_t *from = &_sidata, *to = &_sdata; to < &_edata; ) *to++ = *from++;
    for (uint32_t *to = &_sbss; to < &_ebss; ) *to++ = 0;
    main();
    for (;;) { }
}
static void fault(void) { for (;;) { } }
void ADC_DMA_IRQHandler(void);
void RX_DMA_IRQHandler(void);
void SPI_DMA_IRQHandler(void);
void TX_DMA_IRQHandler(void);
void I2CTX_DMA_IRQHandler(void);
void I2CRX_DMA_IRQHandler(void);
void USART1_IRQHandler(void);
__attribute__((section(".vectors"), used)) void (*const vectors[96])(void) = {
    (void (*)(void))&_estack, Reset_Handler, fault, fault,
#ifdef F1
    [16 + 11] = ADC_DMA_IRQHandler, [16 + 13] = SPI_DMA_IRQHandler, [16 + 14] = TX_DMA_IRQHandler,
    [16 + 15] = RX_DMA_IRQHandler, [16 + 16] = I2CTX_DMA_IRQHandler, [16 + 17] = I2CRX_DMA_IRQHandler,
#else
    [16 + 56] = ADC_DMA_IRQHandler, [16 + 58] = RX_DMA_IRQHandler, [16 + 59] = SPI_DMA_IRQHandler,
    [16 + 70] = TX_DMA_IRQHandler, [16 + 17] = I2CTX_DMA_IRQHandler, [16 + 11] = I2CRX_DMA_IRQHandler,
#endif
    [16 + 37] = USART1_IRQHandler};
