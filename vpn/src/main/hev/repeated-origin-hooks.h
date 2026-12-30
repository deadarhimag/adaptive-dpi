#pragma once
#include <lwip/ip_addr.h>
void probe_udp_pcb(const void *, const ip_addr_t *, u16_t, const ip_addr_t *, u16_t);
void probe_tcp_pcb(const void *, const ip_addr_t *, u16_t, const ip_addr_t *, u16_t);
void probe_udp_frame(const void *, const ip_addr_t *, u16_t, const ip_addr_t *, u16_t);
void probe_retire(const void *);
void probe_connected(const void *, int);
