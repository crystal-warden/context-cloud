/* walk.c: E6, round 2 development case, written for this fixture. Modeled on the round 1 held-out run's false group
 * (prismpath-hw/interp.c's `match` and `N` lines, grouped through one reader that indexes split()[1]): two lines of
 * different arity, read by a reader that only knows a lower bound.
 *   cc -O2 -std=c11 -o walk tool/walk.c */
#include <stdio.h>

int main(int argc, char **argv) {
    unsigned node = 0;
    int edge = argc - 1;
    if (argc > 2) printf("match %d %u\n", edge, node);
    else printf("N %u\n", node);
    (void)argv;
    return 0;
}
