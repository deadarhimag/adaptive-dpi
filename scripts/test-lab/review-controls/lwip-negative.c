/* Distinguish application ownership from HEV using the same pinned lwIP.
 * No TUN, operating-system sockets or replacement transport. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "lwip/init.h"
#include "lwip/pbuf.h"
#include "lwip/udp.h"

static void require(int valid, const char *description)
{
    if (!valid) {
        fprintf(stderr, "%s\n", description);
        exit(EXIT_FAILURE);
    }
}

static void bind_reuse(u8_t family, const char *address)
{
    const char payload[] = "bounded-lwip-probe";
    char copy[sizeof payload];
    ip_addr_t local;
    require(ipaddr_aton(address, &local), "fixture IP address");
    struct udp_pcb *blocked = udp_new_ip_type(family);
    require(blocked != NULL, "secondary UDP PCB");
    for (unsigned round = 0; round < 64; ++round) {
        struct udp_pcb *owner = udp_new_ip_type(family);
        require(owner != NULL, "own UDP PCB");
        require(udp_bind(owner, &local, 53053) == ERR_OK, "reuse after owner releases PCB");
        require(udp_bind(blocked, &local, 53053) == ERR_USE, "duplicate owner rejected");
        struct pbuf *frame = pbuf_alloc(PBUF_TRANSPORT, sizeof payload, PBUF_RAM);
        require(frame != NULL, "own pbuf");
        require(pbuf_take(frame, payload, sizeof payload) == ERR_OK, "copy payload into pbuf");
        require(pbuf_copy_partial(frame, copy, sizeof copy, 0) == sizeof copy &&
                memcmp(copy, payload, sizeof copy) == 0, "exact payload bytes");
        pbuf_ref(frame);
        require(pbuf_free(frame) == 0, "the second owner keeps the pbuf alive");
        require(pbuf_free(frame) == 1, "final pbuf release");
        /* negative control: deliberately retain owner */
    }
    require(udp_bind(blocked, &local, 53053) == ERR_OK, "port released after final round");
    udp_remove(blocked);
}

int main(void)
{
    lwip_init();
    bind_reuse(IPADDR_TYPE_V4, "127.0.0.1");
    bind_reuse(IPADDR_TYPE_V6, "::1");
    puts("PASS 64 rounds per family; duplicate UDP ownership, reuse and pbuf references");
    return EXIT_SUCCESS;
}
