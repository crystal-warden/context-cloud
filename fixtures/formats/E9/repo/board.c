/* board.c: E9, round 2 development case: the same alias in a file whose header is not on this machine, so it does not
 * parse, and whose calls sit under a condition that header would decide; the parse shows neither call, so they are
 * found in the text through the file's own `#define bench_printf printf`, and are unknown with clang's error.
 *   cc -O2 -std=c11 -o board board.c */
#include <stdio.h>
#include "board_sdk_not_here.h"
#define bench_printf printf

int main(void) {
#if BOARD_RISCV
    bench_printf("board riscv %u\n", 1u);
#else
    bench_printf("board arm %u\n", 1u);
#endif
    return 0;
}
