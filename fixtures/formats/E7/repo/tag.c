/* tag.c: E7, round 2 development case, written for this fixture. Modeled on the round 1 held-out run, where
 * core_diff.py read `m` lines under answer.startswith("m ") and was linked to interp.c's `match` lines: two lines of
 * one arity told apart by their leading word.
 *   cc -O2 -std=c11 -o tag tag.c */
#include <stdio.h>

int main(int argc, char **argv) {
    unsigned target = 7;
    int edge = argc - 1;
    if (argc > 2) printf("m %d %u\n", edge, target);
    else printf("match %d %u\n", edge, target);
    (void)argv;
    return 0;
}
