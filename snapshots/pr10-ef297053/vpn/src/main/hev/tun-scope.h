#ifndef ADAPTIVE_TUN_SCOPE_H
#define ADAPTIVE_TUN_SCOPE_H

#include <stddef.h>
#include <string.h>

enum { SCOPE_UNRELATED = -1, SCOPE_INCOMPLETE = -2, SCOPE_FLOWS = 8 };

/* HEV's first packet buffer contains the full IPv4 and transport header prefix.
 * length is the bytes read from TUN, prefix caps the bytes safe to inspect. */
static int tun_scope_flow_mode(const unsigned char address[4], const unsigned char *data,
                               size_t length, size_t prefix, int basic_tcp)
{
    if (prefix == 0)
        return SCOPE_INCOMPLETE;
    if ((data[0] >> 4) == 6)
        return SCOPE_UNRELATED;
    if ((data[0] >> 4) != 4 || prefix < 20)
        return SCOPE_INCOMPLETE;
    if (memcmp(data + 16, address, 4) != 0)
        return SCOPE_UNRELATED;

    unsigned int protocol = data[9];
    if (protocol != 6 && protocol != 17)
        return SCOPE_UNRELATED;
    size_t header = (data[0] & 15u) * 4u;
    size_t total = ((unsigned int)data[2] << 8) | data[3];
    size_t minimum = protocol == 6 ? 20 : 8;
    if (header < 20 || prefix < header + 4 || total != length ||
        total < header + minimum || (data[6] & 0x3f) || data[7])
        return SCOPE_INCOMPLETE;

    unsigned int port = ((unsigned int)data[header + 2] << 8) | data[header + 3];
    if (basic_tcp)
        return protocol == 6 && port == 39052 ? 0 : SCOPE_UNRELATED;
    if (port < 39188 || port > 39193)
        return SCOPE_UNRELATED;
    unsigned int offset = port - 39188;
    unsigned int slot = (offset / 3u) * 4u;
    switch (offset % 3u) {
    case 0: return (int)(slot + (protocol == 17));
    case 1: return protocol == 17 ? (int)(slot + 2) : SCOPE_UNRELATED;
    default: return protocol == 6 ? (int)(slot + 3) : SCOPE_UNRELATED;
    }
}

static int tun_scope_flow(const unsigned char address[4], const unsigned char *data,
                          size_t length, size_t prefix)
{
    return tun_scope_flow_mode(address, data, length, prefix, 0);
}

#endif
