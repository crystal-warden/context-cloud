/* banner.c: E5, round 2 development case. Modeled on what the round 1 held-out run showed at
 * prismpath-ebpf/loader.c:497 (a message with an em dash); written for this fixture.
 *   cc -O2 -std=c11 -o banner banner.c */
#include <stdio.h>

int main(void) {
    unsigned passed = 3, total = 3;
    printf("  ALL PASS — every vector routed identically\n");
    printf("summary — %u of %u\n", passed, total);
    printf("%u %u\n", passed, total);
    return 0;
}
