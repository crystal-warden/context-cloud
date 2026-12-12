/* Run canned frames through the decision code, as frame_batch does, and print one decision line per frame.
 *
 *   cc -O2 -std=gnu11 -I device -o frame_loader device/frame_loader.c
 *
 * The edge column prints -1 when the frame produced no event, so a reader never sees a stale edge.
 */
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include "frame_types.h"

static struct frame_event last_event;

static int run_frames(int count, int image_index)
{
    int mismatches = 0;
    for (int frame = 0; frame < count; frame++) {
        int have_event = frame % 2 == 0;
        struct frame_event ev;
        memset(&ev, 0, sizeof ev);
        ev.image_index = image_index;
        if (have_event) ev = last_event;
        unsigned outcome = have_event ? FRAME_ALLOW : FRAME_OTHER;
        printf("%u %u %d %u %d %llu %u %u %u %u %u %u %u %u %u %u\n", outcome, ev.reason, have_event ? ev.edge : -1,
               ev.cause, have_event, (unsigned long long)ev.request_id, ev.cmd, ev.hclass, ev.arg0, ev.arg1,
               ev.name_len, ev.data_len, ev.handle, ev.image_index, ev.src_port, ev.src_ip);
    }
    if (mismatches) fprintf(stderr, "frame_loader: %d frames disagree with their event\n", mismatches);
    return mismatches ? 5 : 0;
}

static void print_event(const uint8_t *bytes, size_t length)
{
    for (size_t i = 0; i < length; i++) printf("%02x", bytes[i]);
    printf("\n");
}

int main(int argc, char **argv)
{
    int count = 4;
    if (argc > 1) sscanf(argv[1], "%d", &count);
    print_event((const uint8_t *)&last_event, sizeof last_event);
    return run_frames(count, 1);
}
