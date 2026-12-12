/* Decide frames read from stdin and print one decision line per frame.
 * Columns: outcome reason edge cause emitted request_id cmd hclass arg0 arg1 name_len data_len handle image_index src_port src_ip
 *   cc -O2 -std=gnu11 -I device -o frame_batch device/frame_batch.c
 *
 * `ring_used` is 1 when the decision came from the ring slot, and `edge` is -1 when it did not, as frame_loader
 * prints it, so a reader never sees a stale edge. At the end it prints the per verdict counters on
 * stderr.
 */
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include "frame_types.h"

static int ring_used;
static struct frame_event ring_slot;
static __u64 counts[4];

static __u32 decide(const uint8_t *frame, size_t length, struct frame_event *event)
{
    memset(event, 0, sizeof *event);
    event->cmd = length ? frame[0] : 0;
    ring_used = length > 8;
    if (ring_used) ring_slot = *event;
    counts[length ? FRAME_ALLOW : FRAME_OTHER]++;
    return length ? FRAME_ALLOW : FRAME_OTHER;
}

int main(int argc, char **argv)
{
    int image_index = 1;
    for (int i = 1; i + 1 < argc; i++)
        if (strcmp(argv[i], "--image-index") == 0) sscanf(argv[i + 1], "%d", &image_index);
    static uint8_t frame[4096];
    for (;;) {
        size_t length = fread(frame, 1, sizeof frame, stdin);
        if (length == 0) break;
        struct frame_event event;
        __u32 outcome = decide(frame, length, &event);
        const struct frame_event *out = ring_used ? &ring_slot : &event;
        printf("%u %u %d %u %d %llu %u %u %u %u %u %u %u %u %u %u\n", outcome, out->reason, ring_used ? out->edge : -1, out->cause,
               ring_used, (unsigned long long)out->request_id, out->cmd, out->hclass, out->arg0, out->arg1,
               out->name_len, out->data_len, out->handle, out->image_index, out->src_port, out->src_ip);
        fflush(stdout);
    }
    fprintf(stderr, "counters %llu %llu %llu %llu\n", (unsigned long long)counts[0], (unsigned long long)counts[1],
            (unsigned long long)counts[2], (unsigned long long)counts[3]);
    return 0;
}
