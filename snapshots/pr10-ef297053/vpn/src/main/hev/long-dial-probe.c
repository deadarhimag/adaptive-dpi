
#ifdef ADAPTIVE_TEST_HOOKS
#include <arpa/inet.h>
#include <errno.h>
#include <jni.h>
#include <pthread.h>
#include <stdint.h>
#include <sys/socket.h>
#include <lwip/tcp.h>
#include "long-dial-probe.h"
#include "long-dial-state.inc"

static pthread_mutex_t probe_lock = PTHREAD_MUTEX_INITIALIZER;
static Id run_owner, scope_owner;

void adaptive_long_dial_owner(jlong token, int started) {
    pthread_mutex_lock(&probe_lock);
    if (started) run_owner = (Id)token;
    else if (run_owner == (Id)token) {
        if (scope_owner == run_owner) {
            retire(state.generation, state.pcb_session, state.peer);
        }
        run_owner = 0;
    }
    pthread_mutex_unlock(&probe_lock);
}

void adaptive_long_dial_stamp(const void *session, const struct tcp_pcb *pcb) {
    if (!IP_IS_V4(&pcb->remote_ip) || !IP_IS_V4(&pcb->local_ip)) return;
    pthread_mutex_lock(&probe_lock);
    if (run_owner && scope_owner == run_owner)
        stamp(state.generation, (Id)(uintptr_t)session,
              ntohl(ip_2_ip4(&pcb->remote_ip)->addr), pcb->remote_port,
              ntohl(ip_2_ip4(&pcb->local_ip)->addr), pcb->local_port);
    pthread_mutex_unlock(&probe_lock);
}

static int read_address(int fd, int remote, Id *address, Id *port) {
    struct sockaddr_storage storage;
    socklen_t size = sizeof(storage);
    int status = remote ? getpeername(fd, (struct sockaddr *)&storage, &size)
                        : getsockname(fd, (struct sockaddr *)&storage, &size);
    if (status != 0) return 0;
    if (storage.ss_family == AF_INET && size >= sizeof(struct sockaddr_in)) {
        const struct sockaddr_in *v4 = (const struct sockaddr_in *)&storage;
        *address = ntohl(v4->sin_addr.s_addr);
        *port = ntohs(v4->sin_port);
        return 1;
    }
    if (storage.ss_family == AF_INET6 && size >= sizeof(struct sockaddr_in6)) {
        const struct sockaddr_in6 *v6 = (const struct sockaddr_in6 *)&storage;
        if (!IN6_IS_ADDR_V4MAPPED(&v6->sin6_addr)) return 0;
        const uint8_t *bytes = v6->sin6_addr.s6_addr + 12;
        *address = ((Id)bytes[0] << 24) | ((Id)bytes[1] << 16) | ((Id)bytes[2] << 8) | bytes[3];
        *port = ntohs(v6->sin6_port);
        return 1;
    }
    return 0;
}

void adaptive_long_dial_offer(const void *session, int fd) {
    int saved_errno = errno;
    pthread_mutex_lock(&probe_lock);
    if (active(state.generation) && run_owner && scope_owner == run_owner &&
        state.pcb_session == (Id)(uintptr_t)session && !state.retired) {
        Id local, lp, remote, rp;
        if (read_address(fd, 0, &local, &lp) && read_address(fd, 1, &remote, &rp))
            offer(state.generation, (Id)(uintptr_t)session, local, lp, remote, rp);
    }
    pthread_mutex_unlock(&probe_lock);
    errno = saved_errno;
}

void adaptive_long_dial_retire(const void *session) {
    pthread_mutex_lock(&probe_lock);
    retire(state.generation, (Id)(uintptr_t)session, 0);
    pthread_mutex_unlock(&probe_lock);
}

JNIEXPORT jlong JNICALL
Java_org_adaptivedpi_android_vpn_LongDialProbe_nativeArm(JNIEnv *env, jobject self,
                                                        jint source, jint port, jint target) {
    (void)env; (void)self;
    pthread_mutex_lock(&probe_lock);
    Id gen = state.generation + 1;
    if (run_owner && gen <= INT64_MAX &&
        arm(gen, (uint32_t)source, (uint32_t)port, (uint32_t)target)) {
        scope_owner = run_owner;
    } else {
        gen = 0;
    }
    pthread_mutex_unlock(&probe_lock);
    return (jlong)gen;
}

JNIEXPORT jlong JNICALL
Java_org_adaptivedpi_android_vpn_LongDialProbe_nativeClaim(JNIEnv *env, jobject self, jlong gen,
    jint local, jint lp, jint remote, jint rp, jint destination, jint port) {
    (void)env; (void)self;
    static Id serial;
    pthread_mutex_lock(&probe_lock);
    Id peer = 0;
    if (serial < INT64_MAX && run_owner && scope_owner == run_owner &&
        claim((Id)gen, ++serial, 1, (uint32_t)local, (uint32_t)lp,
              (uint32_t)remote, (uint32_t)rp, (uint32_t)destination, (uint32_t)port))
        peer = serial;
    pthread_mutex_unlock(&probe_lock);
    return (jlong)peer;
}

JNIEXPORT void JNICALL
Java_org_adaptivedpi_android_vpn_LongDialProbe_nativeDecision(JNIEnv *env, jobject self,
                                                               jlong gen, jlong peer, jint result) {
    (void)env; (void)self;
    pthread_mutex_lock(&probe_lock);
    if (run_owner && scope_owner == run_owner) decide((Id)gen, (Id)peer, (enum Result)result);
    pthread_mutex_unlock(&probe_lock);
}

JNIEXPORT void JNICALL
Java_org_adaptivedpi_android_vpn_LongDialProbe_nativeRetire(JNIEnv *env, jobject self, jlong gen, jlong peer) {
    (void)env; (void)self;
    pthread_mutex_lock(&probe_lock);
    retire((Id)gen, 0, (Id)peer);
    pthread_mutex_unlock(&probe_lock);
}

JNIEXPORT jint JNICALL
Java_org_adaptivedpi_android_vpn_LongDialProbe_nativeFinish(JNIEnv *env, jobject self, jlong gen) {
    (void)env; (void)self;
    pthread_mutex_lock(&probe_lock);
    int snapshot = finish((Id)gen);
    pthread_mutex_unlock(&probe_lock);
    return snapshot;
}
#endif
