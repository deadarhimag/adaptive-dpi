/* Private JNI adapter candidate for #45. Compiled in isolation, not registered by the app. */
#include <jni.h>
#include <pthread.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <lwip/ip_addr.h>

#include "origin_join.c"

typedef struct {
    const void *live;
    uint64_t serial;
} LiveAssociation;

static pthread_mutex_t gate = PTHREAD_MUTEX_INITIALIZER;
static LiveAssociation native_links[MAX_FLOWS];
static uint64_t last_serial;
static uint32_t fixture_address;
static uint16_t relay_port;
static int basic_tcp;

static uint32_t ipv4(const ip_addr_t *address)
{
    if (!address || !IP_IS_V4(address))
        return 0;
    return lwip_ntohl(ip4_addr_get_u32(ip_2_ip4(address)));
}

static Path incoming(const ip_addr_t *src, u16_t sport, const ip_addr_t *dst, u16_t dport)
{
    return (Path){ipv4(src), ipv4(dst), sport, dport};
}

static int selected(int protocol, Path path)
{
    if (basic_tcp && protocol != TCP)
        return 0;
    return path.dst_ip == fixture_address &&
           (path.dst_port == 39052 || (protocol == UDP && path.dst_port == 39053));
}

static LiveAssociation *live_link(const void *association)
{
    for (unsigned i = 0; i < scope.expected; i++) {
        if (native_links[i].live == association)
            return &native_links[i];
    }
    return 0;
}

static void stamp(const void *association, int protocol, Path path)
{
    pthread_mutex_lock(&gate);
    if (!scope.active || scope.invalid || !association || !selected(protocol, path))
        goto done;
    if (live_link(association) || last_serial == UINT64_MAX) {
        reject();
        goto done;
    }
    for (unsigned i = 0; i < scope.expected; i++) {
        if (!native_links[i].live) {
            uint64_t serial = ++last_serial;
            if (origin_pcb(scope.epoch, serial, protocol, path))
                native_links[i] = (LiveAssociation){association, serial};
            goto done;
        }
    }
    reject();
done:
    pthread_mutex_unlock(&gate);
}

void probe_udp_pcb(const void *association, const ip_addr_t *source, u16_t source_port,
                   const ip_addr_t *destination, u16_t destination_port)
{
    stamp(association, UDP, incoming(source, source_port, destination, destination_port));
}

void probe_tcp_pcb(const void *association, const ip_addr_t *source, u16_t source_port,
                   const ip_addr_t *destination, u16_t destination_port)
{
    stamp(association, TCP, incoming(source, source_port, destination, destination_port));
}

void probe_udp_frame(const void *association, const ip_addr_t *source, u16_t source_port,
                     const ip_addr_t *destination, u16_t destination_port)
{
    pthread_mutex_lock(&gate);
    LiveAssociation *link = scope.active && association ? live_link(association) : 0;
    if (link)
        origin_udp_frame(scope.epoch, link->serial,
                         incoming(source, source_port, destination, destination_port));
    pthread_mutex_unlock(&gate);
}

static int read_address(const struct sockaddr_storage *storage, socklen_t len,
                        uint32_t *address, uint16_t *port)
{
    if (storage->ss_family == AF_INET && len >= sizeof(struct sockaddr_in)) {
        const struct sockaddr_in *v4 = (const struct sockaddr_in *)storage;
        *address = ntohl(v4->sin_addr.s_addr);
        *port = ntohs(v4->sin_port);
        return 1;
    }
    if (storage->ss_family == AF_INET6 && len >= sizeof(struct sockaddr_in6)) {
        const struct sockaddr_in6 *v6 = (const struct sockaddr_in6 *)storage;
        if (v6->sin6_scope_id || !IN6_IS_ADDR_V4MAPPED(&v6->sin6_addr))
            return 0;
        const uint8_t *b = v6->sin6_addr.s6_addr + 12;
        *address = (uint32_t)b[0] << 24 | (uint32_t)b[1] << 16 | (uint32_t)b[2] << 8 | b[3];
        *port = ntohs(v6->sin6_port);
        return 1;
    }
    return 0;
}

static int read_control(int fd, Path *path)
{
    struct sockaddr_storage local = {0}, remote = {0};
    socklen_t local_len = sizeof(local), remote_len = sizeof(remote);
    return fd >= 0 &&
           getsockname(fd, (struct sockaddr *)&local, &local_len) == 0 &&
           getpeername(fd, (struct sockaddr *)&remote, &remote_len) == 0 &&
           read_address(&local, local_len, &path->src_ip, &path->src_port) &&
           read_address(&remote, remote_len, &path->dst_ip, &path->dst_port);
}

void probe_connected(const void *association, int fd)
{
    pthread_mutex_lock(&gate);
    LiveAssociation *link = scope.active && association ? live_link(association) : 0;
    if (link) {
        Path path = {0};
        if (!read_control(fd, &path) || path.dst_port != relay_port)
            reject();
        else
            origin_offer(scope.epoch, link->serial, path);
    }
    pthread_mutex_unlock(&gate);
}

void probe_retire(const void *association)
{
    pthread_mutex_lock(&gate);
    LiveAssociation *link = scope.active && association ? live_link(association) : 0;
    if (link) {
        origin_retire(scope.epoch, link->serial);
        link->live = 0;
    }
    pthread_mutex_unlock(&gate);
}

#define JNI_METHOD(name) Java_org_adaptivedpi_android_vpn_RepeatedOriginNative_##name

static jboolean arm_capture(jlong epoch, jint expected, jint fixture, jint relay, int basic)
{
    if (epoch <= 0 || expected <= 0 || !fixture || relay <= 0 || relay > 65535)
        return JNI_FALSE;
    pthread_mutex_lock(&gate);
    int ok = origin_arm((uint64_t)epoch, (unsigned)expected);
    if (ok) {
        basic_tcp = basic;
        fixture_address = (uint32_t)fixture;
        relay_port = (uint16_t)relay;
        for (unsigned i = 0; i < scope.expected; i++)
            native_links[i] = (LiveAssociation){0};
    }
    pthread_mutex_unlock(&gate);
    return ok ? JNI_TRUE : JNI_FALSE;
}

JNIEXPORT jboolean JNICALL JNI_METHOD(arm)(JNIEnv *env, jobject self, jlong epoch,
                                            jint expected, jint fixture, jint relay)
{
    (void)env; (void)self;
    return arm_capture(epoch, expected, fixture, relay, 0);
}

JNIEXPORT jboolean JNICALL JNI_METHOD(armBasic)(JNIEnv *env, jobject self, jlong epoch, jint fixture, jint relay)
{
    (void)env; (void)self;
    return arm_capture(epoch, 1, fixture, relay, 1);
}

static Path java_path(jint src, jint sport, jint dst, jint dport)
{
    if (sport <= 0 || sport > 65535 || dport <= 0 || dport > 65535)
        return (Path){0};
    return (Path){(uint32_t)src, (uint32_t)dst, (uint16_t)sport, (uint16_t)dport};
}

JNIEXPORT jboolean JNICALL JNI_METHOD(client)(JNIEnv *env, jobject self, jlong epoch, jlong id,
                                               jint protocol, jint src, jint sport, jint dst, jint dport)
{
    (void)env; (void)self;
    Path path = java_path(src, sport, dst, dport);
    pthread_mutex_lock(&gate);
    int ok = 0;
    if (accepts((uint64_t)epoch))
        ok = id > 0 && selected(protocol, path) ?
            origin_client((uint64_t)epoch, (uint64_t)id, protocol, path) : reject();
    pthread_mutex_unlock(&gate);
    return ok ? JNI_TRUE : JNI_FALSE;
}

/* Called after auth and command, at the same live peer and before outbound forwarding. */
JNIEXPORT jboolean JNICALL JNI_METHOD(peer)(JNIEnv *env, jobject self, jlong epoch, jlong peer,
                                         jint command, jint src, jint sport, jint dst, jint dport)
{
    (void)env; (void)self;
    Path path = java_path(src, sport, dst, dport);
    pthread_mutex_lock(&gate);
    int ok = 0;
    if (accepts((uint64_t)epoch)) {
        if (peer <= 0 || path.src_port != relay_port)
            reject();
        else
            ok = origin_peer((uint64_t)epoch, (uint64_t)peer, command, 1, path);
    }
    pthread_mutex_unlock(&gate);
    return ok ? JNI_TRUE : JNI_FALSE;
}

/* TCP peer may precede the client's return from connect. Bind only on first payload I/O. */
JNIEXPORT jlong JNICALL JNI_METHOD(bindPeer)(JNIEnv *env, jobject self, jlong epoch, jlong peer)
{
    (void)env; (void)self;
    pthread_mutex_lock(&gate);
    uint64_t client = peer > 0 ? origin_bind_peer((uint64_t)epoch, (uint64_t)peer) : 0;
    pthread_mutex_unlock(&gate);
    return (jlong)client;
}

JNIEXPORT void JNICALL JNI_METHOD(closed)(JNIEnv *env, jobject self, jlong epoch, jlong client)
{
    (void)env; (void)self;
    pthread_mutex_lock(&gate);
    origin_client_close((uint64_t)epoch, (uint64_t)client);
    pthread_mutex_unlock(&gate);
}

JNIEXPORT jboolean JNICALL JNI_METHOD(seal)(JNIEnv *env, jobject self, jlong epoch, jboolean clean)
{
    (void)env; (void)self;
    pthread_mutex_lock(&gate);
    int ok = origin_seal((uint64_t)epoch, clean == JNI_TRUE);
    pthread_mutex_unlock(&gate);
    return ok ? JNI_TRUE : JNI_FALSE;
}

JNIEXPORT jint JNICALL JNI_METHOD(sealBasic)(JNIEnv *env, jobject self, jlong epoch, jboolean clean)
{
    (void)env; (void)self;
    pthread_mutex_lock(&gate);
    int observed = basic_tcp ? origin_seal_basic((uint64_t)epoch, clean == JNI_TRUE) : 0;
    pthread_mutex_unlock(&gate);
    return (jint)observed;
}
