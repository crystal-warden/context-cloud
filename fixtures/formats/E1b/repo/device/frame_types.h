#ifndef FRAME_TYPES_H
#define FRAME_TYPES_H

typedef signed int __s32;
typedef unsigned int __u32;
typedef unsigned long long __u64;

enum frame_outcome { FRAME_OTHER = 0, FRAME_ALLOW = 1, FRAME_DROP = 2 };

/* What one decided frame reports. `edge` is only meaningful when `emitted` is set by the caller. */
struct frame_event {
    __u32 reason;
    __s32 edge;
    __u32 cause;
    __u64 request_id;
    __u32 cmd, hclass, arg0, arg1;
    __u32 name_len, data_len, handle, image_index;
    __u32 src_port, src_ip;
};

#endif
