/* Исследовательский релей для двух унаследованных loopback-сокетов. */
#define _POSIX_C_SOURCE 200809L
#include <arpa/inet.h>
#include <errno.h>
#include <limits.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>

enum { BUFFER_BYTES = 16384, IO_TIMEOUT_MS = 3000 };

struct direction {
    int from;
    int to;
    int failed;
};

static int number(const char *value, int maximum)
{
    char *end;
    errno = 0;
    long result = strtol(value, &end, 10);
    return errno || end == value || *end || result < 0 || result > maximum ? -1 : (int)result;
}

static int loopback(const struct sockaddr_storage *address)
{
    if (address->ss_family == AF_INET) {
        const struct sockaddr_in *ipv4 = (const struct sockaddr_in *)address;
        return ipv4->sin_addr.s_addr == htonl(INADDR_LOOPBACK);
    }
    if (address->ss_family == AF_INET6) {
        const struct sockaddr_in6 *ipv6 = (const struct sockaddr_in6 *)address;
        return IN6_IS_ADDR_LOOPBACK(&ipv6->sin6_addr);
    }
    return 0;
}

static int fixture_socket(int fd, int expected_type)
{
    struct sockaddr_storage local = {0}, peer = {0};
    socklen_t local_length = sizeof(local), peer_length = sizeof(peer);
    int type = 0;
    socklen_t type_length = sizeof(type);
    return getsockopt(fd, SOL_SOCKET, SO_TYPE, &type, &type_length) == 0 && type == expected_type
        && getsockname(fd, (struct sockaddr *)&local, &local_length) == 0 && loopback(&local)
        && getpeername(fd, (struct sockaddr *)&peer, &peer_length) == 0 && loopback(&peer);
}

static int write_stream(int fd, const char *buffer, size_t size)
{
    while (size) {
        ssize_t sent = send(fd, buffer, size, 0);
        if (sent < 0 && errno == EINTR)
            continue;
        if (sent <= 0)
            return -1;
        buffer += sent;
        size -= (size_t)sent;
    }
    return 0;
}

static void *copy_stream(void *argument)
{
    struct direction *direction = argument;
    char buffer[BUFFER_BYTES];
    for (;;) {
        ssize_t received = recv(direction->from, buffer, sizeof(buffer), 0);
        if (received < 0 && errno == EINTR)
            continue;
        if (received == 0 && shutdown(direction->to, SHUT_WR) == 0)
            return NULL;
        if (received <= 0 || write_stream(direction->to, buffer, (size_t)received) != 0) {
            direction->failed = 1;
            shutdown(direction->from, SHUT_RDWR);
            shutdown(direction->to, SHUT_RDWR);
            return NULL;
        }
    }
}

static int relay_stream(int left, int right)
{
    struct direction forward = {left, right, 0}, reverse = {right, left, 0};
    pthread_t thread;
    if (pthread_create(&thread, NULL, copy_stream, &forward))
        return 1;
    copy_stream(&reverse);
    if (pthread_join(thread, NULL))
        return 1;
    return forward.failed || reverse.failed;
}

static int relay_datagrams(int left, int right, int count)
{
    struct pollfd peers[2] = {{left, POLLIN, 0}, {right, POLLIN, 0}};
    char buffer[BUFFER_BYTES];
    while (count) {
        int ready = poll(peers, 2, IO_TIMEOUT_MS);
        if (ready < 0 && errno == EINTR)
            continue;
        if (ready <= 0)
            return 1;
        for (int index = 0; index < 2 && count; ++index) {
            if (peers[index].revents & (POLLNVAL | POLLERR | POLLHUP))
                return 1;
            if (!(peers[index].revents & POLLIN))
                continue;
            struct iovec data = {buffer, sizeof(buffer)};
            struct msghdr message = {.msg_iov = &data, .msg_iovlen = 1};
            ssize_t received = recvmsg(peers[index].fd, &message, 0);
            if (received >= 0 && (message.msg_flags & MSG_TRUNC)) {
                fputs("fixture: oversized UDP datagram\n", stderr);
                return 3;
            }
            if (received < 0 || send(peers[1 - index].fd, buffer, (size_t)received, 0) != received)
                return 1;
            --count;
        }
    }
    return 0;
}

int main(int argc, char **argv)
{
    if (argc != 4 && argc != 5)
        return 2;
    int left = number(argv[2], INT_MAX), right = number(argv[3], INT_MAX);
    if (left < 3 || right < 3 || left == right)
        return 2;
    signal(SIGPIPE, SIG_IGN);
    if (argc == 4 && strcmp(argv[1], "tcp") == 0) {
        if (!fixture_socket(left, SOCK_STREAM) || !fixture_socket(right, SOCK_STREAM))
            return 2;
        return relay_stream(left, right);
    }
    if (argc == 5 && strcmp(argv[1], "udp") == 0) {
        int count = number(argv[4], 32);
        if (count <= 0 || !fixture_socket(left, SOCK_DGRAM) || !fixture_socket(right, SOCK_DGRAM))
            return 2;
        return relay_datagrams(left, right, count);
    }
    return 2;
}
