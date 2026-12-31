/* Fixed-target loopback experiment. One owner polls lwIP, the packet FD and bounded local flows. */
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#include "lwip/init.h"
#include "lwip/ip.h"
#include "lwip/netif.h"
#include "lwip/priv/tcp_priv.h"
#include "lwip/udp.h"

enum {
    PORT = 18080, MTU = 1280, TCP_BUFFER = 8192, UDP_BUFFER = 1200,
    TCP_LIMIT = 2, UDP_LIMIT = 8, UDP_IDLE_MS = 3000
};

struct tcp_flow {
    struct tcp_pcb *stream;
    int fd;
    bool connecting, client_eof, server_eof, write_closed;
    uint8_t pending[TCP_BUFFER];
    size_t queued, sent;
};

struct udp_flow {
    ip_addr_t peer;
    u16_t port;
    int fd;
    int64_t last_active;
};

struct probe {
    struct netif interface;
    struct udp_pcb *datagrams;
    struct tcp_flow tcp[TCP_LIMIT];
    struct udp_flow udp[UDP_LIMIT];
    int tun, service_tcp, service_udp;
    unsigned timer_ticks;
};

static int open_local(int kind, int port, bool *connecting)
{
    struct sockaddr_in endpoint = {
        .sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK), .sin_port = htons(port),
    };
    int fd = socket(AF_INET, kind | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    if (fd < 0)
        return -1;
    if (connect(fd, (struct sockaddr *)&endpoint, sizeof endpoint) == 0) {
        *connecting = false;
        return fd;
    }
    if (errno == EINPROGRESS) {
        *connecting = true;
        return fd;
    }
    close(fd);
    return -1;
}

static err_t output_packet(struct netif *interface, struct pbuf *packet)
{
    struct probe *state = interface->state;
    uint8_t bytes[MTU];
    if (packet->tot_len > sizeof bytes || pbuf_copy_partial(packet, bytes, packet->tot_len, 0) != packet->tot_len)
        return ERR_BUF;
    return write(state->tun, bytes, packet->tot_len) == packet->tot_len ? ERR_OK : ERR_IF;
}

static err_t output_v4(struct netif *interface, struct pbuf *packet, const ip4_addr_t *destination)
{
    (void)destination;
    return output_packet(interface, packet);
}

static err_t output_v6(struct netif *interface, struct pbuf *packet, const ip6_addr_t *destination)
{
    (void)destination;
    return output_packet(interface, packet);
}

static err_t setup_netif(struct netif *interface)
{
    interface->mtu = MTU;
    interface->output = output_v4;
    interface->output_ip6 = output_v6;
    return ERR_OK;
}

static void clear_tcp(struct tcp_flow *flow)
{
    close(flow->fd);
    *flow = (struct tcp_flow){.fd = -1};
}

static void tcp_error(void *owner, err_t error)
{
    (void)error;
    /* lwIP already owns and has released the PCB on this path. */
    clear_tcp(owner);
}

static void abort_tcp(struct tcp_flow *flow)
{
    tcp_err(flow->stream, NULL);
    tcp_abort(flow->stream);
    clear_tcp(flow);
}

static err_t receive_tcp(void *owner, struct tcp_pcb *pcb, struct pbuf *packet, err_t error)
{
    struct tcp_flow *flow = owner;
    if (error != ERR_OK)
        return error;
    if (!packet) {
        flow->client_eof = true;
        return ERR_OK;
    }
    if (packet->tot_len > sizeof flow->pending - (flow->queued - flow->sent))
        return ERR_MEM;
    if (flow->sent) {
        memmove(flow->pending, flow->pending + flow->sent, flow->queued - flow->sent);
        flow->queued -= flow->sent;
        flow->sent = 0;
    }
    size_t count = pbuf_copy_partial(packet, flow->pending + flow->queued, packet->tot_len, 0);
    flow->queued += count;
    tcp_recved(pcb, (u16_t)count);
    pbuf_free(packet);
    return ERR_OK;
}

static err_t accept_tcp(void *owner, struct tcp_pcb *pcb, err_t error)
{
    struct probe *state = owner;
    if (error == ERR_OK) {
        for (size_t i = 0; i < TCP_LIMIT; i++) {
            struct tcp_flow *flow = &state->tcp[i];
            if (flow->fd >= 0)
                continue;
            int fd = open_local(SOCK_STREAM, state->service_tcp, &flow->connecting);
            if (fd < 0)
                break;
            flow->fd = fd;
            flow->stream = pcb;
            tcp_arg(pcb, flow);
            tcp_recv(pcb, receive_tcp);
            tcp_err(pcb, tcp_error);
            return ERR_OK;
        }
    }
    tcp_abort(pcb);
    return ERR_ABRT;
}

static int64_t milliseconds(void);

static void clear_udp(struct udp_flow *flow)
{
    close(flow->fd);
    flow->fd = -1;
}

static struct udp_flow *udp_owner(struct probe *state, const ip_addr_t *peer, u16_t port)
{
    struct udp_flow *available = NULL;
    for (size_t i = 0; i < UDP_LIMIT; i++) {
        struct udp_flow *flow = &state->udp[i];
        if (flow->fd >= 0 && flow->port == port && ip_addr_cmp(peer, &flow->peer))
            return flow;
        if (flow->fd < 0 && !available)
            available = flow;
    }
    if (!available)
        return NULL;
    bool connecting = false;
    int fd = open_local(SOCK_DGRAM, state->service_udp, &connecting);
    if (fd < 0)
        return NULL;
    if (connecting) {
        close(fd);
        return NULL;
    }
    available->fd = fd;
    available->port = port;
    ip_addr_copy(available->peer, *peer);
    return available;
}

static void receive_udp(void *owner, struct udp_pcb *pcb, struct pbuf *packet,
                        const ip_addr_t *peer, u16_t port)
{
    struct probe *state = owner;
    uint8_t bytes[UDP_BUFFER];
    (void)pcb;
    int64_t now = milliseconds();
    if (now >= 0 && packet->tot_len <= sizeof bytes
            && pbuf_copy_partial(packet, bytes, packet->tot_len, 0) == packet->tot_len) {
        struct udp_flow *flow = udp_owner(state, peer, port);
        if (flow) {
            if (send(flow->fd, bytes, packet->tot_len, 0) == packet->tot_len)
                flow->last_active = now;
            else
                clear_udp(flow);
        }
    }
    pbuf_free(packet);
}

static bool send_udp_response(struct udp_pcb *pcb, struct udp_flow *flow)
{
    uint8_t bytes[UDP_BUFFER + 1];
    ssize_t count = recv(flow->fd, bytes, sizeof bytes, 0);
    if (count < 0 || count > UDP_BUFFER)
        return false;
    struct pbuf *packet = pbuf_alloc(PBUF_TRANSPORT, (u16_t)count, PBUF_RAM);
    if (!packet)
        return false;
    err_t error = count ? pbuf_take(packet, bytes, (u16_t)count) : ERR_OK;
    if (error == ERR_OK)
        error = udp_sendto(pcb, packet, &flow->peer, flow->port);
    pbuf_free(packet);
    return error == ERR_OK;
}

static bool service_tcp(struct tcp_flow *flow, short events)
{
    int fd = flow->fd;
    if (events & (POLLERR | POLLNVAL))
        return false;
    if (flow->connecting && events) {
        int error;
        socklen_t length = sizeof error;
        if (getsockopt(fd, SOL_SOCKET, SO_ERROR, &error, &length) || error)
            return false;
        flow->connecting = false;
    }
    if (!flow->connecting && (events & POLLOUT) && flow->sent < flow->queued) {
        ssize_t count = send(fd, flow->pending + flow->sent, flow->queued - flow->sent, MSG_NOSIGNAL);
        if (count < 0 && errno != EAGAIN && errno != EWOULDBLOCK)
            return false;
        if (count > 0)
            flow->sent += (size_t)count;
        if (flow->sent == flow->queued)
            flow->sent = flow->queued = 0;
    }
    if (!flow->connecting && flow->client_eof && !flow->queued && !flow->write_closed) {
        if (shutdown(fd, SHUT_WR))
            return false;
        flow->write_closed = true;
    }
    if (!flow->connecting && !flow->server_eof && (events & (POLLIN | POLLHUP))) {
        uint8_t response[4096];
        u16_t limit = tcp_sndbuf(flow->stream);
        if (limit > sizeof response)
            limit = sizeof response;
        if (limit) {
            ssize_t count = recv(fd, response, limit, 0);
            if (count > 0) {
                if (tcp_write(flow->stream, response, (u16_t)count, TCP_WRITE_FLAG_COPY) != ERR_OK
                        || tcp_output(flow->stream) != ERR_OK)
                    return false;
            } else if (count == 0) {
                flow->server_eof = true;
            } else if (errno != EAGAIN && errno != EWOULDBLOCK) {
                return false;
            }
        }
    }
    if (flow->write_closed && flow->server_eof) {
        struct tcp_pcb *pcb = flow->stream;
        /* A closing PCB may outlive the reusable application slot. */
        tcp_arg(pcb, NULL);
        tcp_recv(pcb, NULL);
        tcp_err(pcb, NULL);
        if (tcp_close(pcb) != ERR_OK)
            tcp_abort(pcb);
        clear_tcp(flow);
    }
    return true;
}

static bool read_tun(struct probe *state)
{
    uint8_t bytes[MTU + 1];
    ssize_t count = read(state->tun, bytes, sizeof bytes);
    if (count <= 0 || count > MTU)
        return false;
    struct pbuf *packet = pbuf_alloc(PBUF_RAW, (u16_t)count, PBUF_RAM);
    if (!packet)
        return false;
    if (pbuf_take(packet, bytes, (u16_t)count) != ERR_OK
            || state->interface.input(packet, &state->interface) != ERR_OK) {
        pbuf_free(packet);
        return false;
    }
    return true;
}

static int64_t milliseconds(void)
{
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now))
        return -1;
    return (int64_t)now.tv_sec * 1000 + now.tv_nsec / 1000000;
}

static bool event_loop(struct probe *state, int stop)
{
    int64_t next_tick = milliseconds() + TCP_TMR_INTERVAL;
    for (;;) {
        int64_t now = milliseconds();
        if (now < 0)
            return false;
        if (now >= next_tick) {
            tcp_tmr();
            state->timer_ticks++;
            next_tick = now + TCP_TMR_INTERVAL;
        }
        struct pollfd fds[2 + TCP_LIMIT + UDP_LIMIT] = {{stop, POLLIN, 0}, {state->tun, POLLIN, 0}};
        for (size_t i = 0; i < TCP_LIMIT; i++) {
            struct tcp_flow *flow = &state->tcp[i];
            short events = flow->server_eof ? 0 : POLLIN;
            if (flow->connecting || flow->sent < flow->queued)
                events |= POLLOUT;
            fds[2 + i] = (struct pollfd){flow->fd, events, 0};
        }
        for (size_t i = 0; i < UDP_LIMIT; i++) {
            struct udp_flow *flow = &state->udp[i];
            if (flow->fd >= 0 && now - flow->last_active >= UDP_IDLE_MS)
                clear_udp(flow);
            fds[2 + TCP_LIMIT + i] = (struct pollfd){flow->fd, POLLIN, 0};
        }
        int count = poll(fds, sizeof fds / sizeof *fds, (int)(next_tick - now));
        if (count < 0) {
            if (errno == EINTR)
                continue;
            return false;
        }
        if (fds[0].revents) {
            char command;
            return read(stop, &command, 1) == 1 && command == 'q';
        }
        /* Dispatch the sampled sockets before packet input can reuse their slots. */
        for (size_t i = 0; i < TCP_LIMIT; i++) {
            struct tcp_flow *flow = &state->tcp[i];
            if (flow->fd >= 0 && !service_tcp(flow, fds[2 + i].revents))
                abort_tcp(flow);
        }
        for (size_t i = 0; i < UDP_LIMIT; i++) {
            struct udp_flow *flow = &state->udp[i];
            short events = fds[2 + TCP_LIMIT + i].revents;
            if (events && (events != POLLIN || !send_udp_response(state->datagrams, flow)))
                clear_udp(flow);
        }
        if (fds[1].revents && !read_tun(state))
            return false;
    }
}

static int bounded_integer(const char *text, int low, int high)
{
    char *end;
    long number = strtol(text, &end, 10);
    return *text && !*end && low <= number && number <= high ? (int)number : -1;
}

int main(int argc, char **argv)
{
    const bool dns_fixture = argc == 7 && strcmp(argv[6], "--dns") == 0;
    if (argc != 6 && !dns_fixture)
        return 2;
    struct probe state = {0};
    for (size_t i = 0; i < TCP_LIMIT; i++)
        state.tcp[i].fd = -1;
    for (size_t i = 0; i < UDP_LIMIT; i++)
        state.udp[i].fd = -1;
    state.tun = bounded_integer(argv[1], 3, 1048575);
    int stop = bounded_integer(argv[2], 3, 1048575);
    state.service_tcp = bounded_integer(argv[3], 1024, 65535);
    state.service_udp = bounded_integer(argv[4], 1024, 65535);
    int family = bounded_integer(argv[5], 4, 6);
    if (state.tun < 0 || stop < 0 || state.service_tcp < 0 || state.service_udp < 0 || (family != 4 && family != 6))
        return 2;

    lwip_init();
    ip_addr_t target;
    if (!ipaddr_aton(family == 4 ? "192.0.2.2" : "2001:db8::2", &target))
        return 2;
    if (!netif_add_noaddr(&state.interface, &state, setup_netif, ip_input))
        return 2;
    if (family == 4)
        netif_set_addr(&state.interface, ip_2_ip4(&target), IP4_ADDR_ANY4, IP4_ADDR_ANY4);
    else {
        s8_t index = -1;
        if (netif_add_ip6_address(&state.interface, ip_2_ip6(&target), &index) != ERR_OK || index < 0) {
            netif_remove(&state.interface);
            return 2;
        }
        netif_ip6_addr_set_state(&state.interface, index, IP6_ADDR_PREFERRED);
    }
    netif_set_up(&state.interface);
    netif_set_link_up(&state.interface);
    netif_set_default(&state.interface);

    struct tcp_pcb *listener = tcp_new_ip_type(IP_GET_TYPE(&target));
    bool ok = false;
    state.datagrams = udp_new_ip_type(IP_GET_TYPE(&target));
    if (!listener || !state.datagrams)
        goto cleanup;
    tcp_bind_netif(listener, &state.interface);
    udp_bind_netif(state.datagrams, &state.interface);
    if (tcp_bind(listener, &target, PORT) != ERR_OK ||
        udp_bind(state.datagrams, &target, dns_fixture ? 53 : PORT) != ERR_OK)
        goto cleanup;
    struct tcp_pcb *acceptor = tcp_listen(listener);
    if (!acceptor)
        goto cleanup;
    listener = acceptor;
    tcp_arg(listener, &state);
    tcp_accept(listener, accept_tcp);
    udp_recv(state.datagrams, receive_udp, &state);
    ok = event_loop(&state, stop);
cleanup:
    for (size_t i = 0; i < TCP_LIMIT; i++)
        if (state.tcp[i].fd >= 0)
            abort_tcp(&state.tcp[i]);
    for (size_t i = 0; i < UDP_LIMIT; i++)
        if (state.udp[i].fd >= 0)
            clear_udp(&state.udp[i]);
    if (listener)
        tcp_close(listener);
    if (state.datagrams)
        udp_remove(state.datagrams);
    netif_remove(&state.interface);
    bool retained = fcntl(state.tun, F_GETFD) >= 0;
    printf("stopObserved=%d netifRemoved=1 externalFdRetained=%d timerTicks=%u\n",
           ok, retained, state.timer_ticks);
    return ok && retained ? 0 : 1;
}
