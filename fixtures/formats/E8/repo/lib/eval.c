/* eval.c: E8, round 2 development case, written for this fixture. Modeled on the round 1 held-out run, where
 * a differential script compiled an interpreter source with -DINTERP_NO_MAIN, which leaves its CLI modes (and their
 * printfs) unused, and was still linked to them: a print in a static function only main calls, and a print in main,
 * which a -D leaves out.
 *   cc -O2 -std=c11 -o eval lib/eval.c */
#include <stdio.h>

static int evaluate(int x) { return x * 2; }

static int mode_eval(int x) {
    printf("match %d %u\n", evaluate(x), (unsigned)x);
    return 0;
}

int eval_node(int x) { return evaluate(x); }

#ifndef EVAL_NO_MAIN
int main(int argc, char **argv) {
    (void)argv;
    printf("done %d %d\n", argc, 0);
    return mode_eval(argc);
}
#endif
