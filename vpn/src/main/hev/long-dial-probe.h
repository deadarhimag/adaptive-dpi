
#ifndef ADAPTIVE_LONG_DIAL_PROBE_H
#define ADAPTIVE_LONG_DIAL_PROBE_H
#ifdef ADAPTIVE_TEST_HOOKS
#include <jni.h>
struct tcp_pcb;
void adaptive_long_dial_owner(jlong token, int started);
void adaptive_long_dial_stamp(const void *session, const struct tcp_pcb *pcb);
void adaptive_long_dial_offer(const void *session, int fd);
void adaptive_long_dial_retire(const void *session);
#endif
#endif
