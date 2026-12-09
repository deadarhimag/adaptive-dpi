/* Общий драйвер Linux-опыта. Переданный TUN FD остаётся у вызывающей стороны. */
#define _GNU_SOURCE
#include <errno.h>
#include <limits.h>
#include <net/if.h>
#include <linux/if_tun.h>
#include <poll.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/resource.h>
#include <unistd.h>

#include "hev-main.h"
#include "transport-diagnostics.h"

static atomic_bool finished;
static atomic_bool stop_requested;
static atomic_uint diagnostics;

void adaptive_transport_fault(int phase, int result, int native_errno)
{
    (void)phase;
    (void)result;
    (void)native_errno;
    atomic_fetch_add_explicit(&diagnostics, 1, memory_order_relaxed);
}

static int descriptor(const char *text)
{
    char *end;
    errno = 0;
    long value = strtol(text, &end, 10);
    return errno || end == text || *end || value < 3 || value > INT_MAX ? -1 : (int)value;
}

static void *wait_for_stop(void *arg)
{
    struct pollfd control = {*(int *)arg, POLLIN, 0};
    while (!atomic_load_explicit(&finished, memory_order_acquire)) {
        int ready = poll(&control, 1, 50);
        if (ready < 0 && errno == EINTR)
            continue;
        if (ready < 0)
            return NULL;
        if (ready > 0) {
            char request;
            if ((control.revents & POLLIN) && read(control.fd, &request, 1) == 1 && request == 'q') {
                atomic_store_explicit(&stop_requested, true, memory_order_release);
                hev_socks5_tunnel_quit();
            }
            return NULL;
        }
    }
    return NULL;
}

int main(int argc, char **argv)
{
    if (argc != 4)
        return 2;
    int tun = descriptor(argv[2]), control = descriptor(argv[3]);
    struct ifreq expected = {0}, actual = {0};
    if (tun < 0 || control < 0 || tun == control || ioctl(tun, TUNGETIFF, &expected) < 0)
        return 2;
    pthread_t stop;
    if (pthread_create(&stop, NULL, wait_for_stop, &control) != 0)
        return 2;
    int result = hev_socks5_tunnel_main_from_file(argv[1], tun);
    atomic_store_explicit(&finished, true, memory_order_release);
    if (pthread_join(stop, NULL) != 0 || !atomic_load_explicit(&stop_requested, memory_order_acquire)
            || result != 0 || ioctl(tun, TUNGETIFF, &actual) < 0
            || strncmp(expected.ifr_name, actual.ifr_name, IFNAMSIZ) != 0)
        return 1;
    struct rusage usage;
    if (getrusage(RUSAGE_SELF, &usage) != 0)
        return 1;
    printf("stopObserved=1 externalFdRetained=1 diagnostics=%u maxRssKiB=%ld\n",
           atomic_load_explicit(&diagnostics, memory_order_relaxed), usage.ru_maxrss);
    return 0;
}
