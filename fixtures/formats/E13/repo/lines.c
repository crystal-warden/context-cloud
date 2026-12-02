/* lines.c: E12, round 3 development case, written for this fixture: the producer of E10, read by
 * readers that select lines by a regex or by membership of the first word. A line led
 * by `m` and one led by `t`, of one arity.
 *   cc -O2 -std=c11 -o lines lines.c */
#include <stdio.h>

int main(int argc, char **argv) {
    unsigned target = 7;
    int edge = argc - 1;
    (void)argv;
    printf("m %d %u\n", edge, target);
    printf("t %d %u\n", edge, target);
    return 0;
}
