/* lines.c: E10, round 3 development case, written for this fixture. Modeled on what the round 2 held-out run showed:
 * a reader that skips every line but one word's with `if not line.startswith("m "): continue` was linked to a line led
 * by another word. Two lines of one arity, led by `m` and by `t`.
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
