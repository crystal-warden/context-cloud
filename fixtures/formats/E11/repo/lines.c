/* lines.c: E11, round 3 development case, written for this fixture: the producer of E10, read by a reader that
 * takes every 3 part line, so the two lines are compared and differ only in their leading word, led
 * by `m` and by `t`.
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
