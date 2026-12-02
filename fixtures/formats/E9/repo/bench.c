/* bench.c: E9, round 2 development case, written for this fixture. Modeled on the round 1 held-out run's
 * prismpath-hw/codec-bench/rp2350/rp_bench.c, which calls printf through `#define bench_printf printf`.
 *   cc -O2 -std=c11 -o bench bench.c */
#include <stdio.h>
#define bench_printf printf
#define LOG(...) fprintf(stderr, __VA_ARGS__)

int main(void) {
    unsigned events = 4, total_us = 9;
    bench_printf("bench %u %u\n", events, total_us);
    LOG("bench: %u events\n", events);
    return 0;
}
