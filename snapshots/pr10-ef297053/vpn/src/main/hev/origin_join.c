#include <stdint.h>

#if defined(_WIN32)
#define EXPORT __declspec(dllexport)
#else
#define EXPORT __attribute__((visibility("default")))
#endif

enum { TCP = 1, UDP = 2, MAX_FLOWS = 36 };
enum { LOOPBACK = 0x7f000001 };

typedef struct {
    uint32_t src_ip;
    uint32_t dst_ip;
    uint16_t src_port;
    uint16_t dst_port;
} Path;

typedef struct {
    uint64_t id;
    Path origin;
    int protocol;
    int closed;
    uint64_t association;
} Client;

typedef struct {
    uint64_t id;
    Path origin;
    Path control;
    int protocol;
    int usable_frame;
    uint64_t peer;
    int retired;
    uint64_t client;
} Association;

typedef struct {
    uint64_t epoch;
    unsigned expected;
    unsigned clients_used;
    unsigned associations_used;
    int active;
    int invalid;
    Client clients[MAX_FLOWS];
    Association associations[MAX_FLOWS];
} Scope;

/* Host prototype uses a single event stream. A live adapter must serialize this scope. */
static Scope scope;

static int accepts(uint64_t epoch)
{
    return scope.active && !scope.invalid && scope.epoch == epoch;
}

static int reject(void)
{
    scope.invalid = 1;
    return 0;
}

static int path_valid(Path path)
{
    return path.src_ip && path.dst_ip && path.src_port && path.dst_port;
}

static int path_equal(Path a, Path b)
{
    return a.src_ip == b.src_ip && a.dst_ip == b.dst_ip &&
           a.src_port == b.src_port && a.dst_port == b.dst_port;
}

static Path reversed(Path path)
{
    return (Path){path.dst_ip, path.src_ip, path.dst_port, path.src_port};
}

static int loopback(Path path)
{
    return path_valid(path) && path.src_ip == LOOPBACK && path.dst_ip == LOOPBACK &&
           path.src_port != path.dst_port;
}

static int protocol_valid(int protocol)
{
    return protocol == TCP || protocol == UDP;
}

static Association *association_by_id(uint64_t id)
{
    for (unsigned i = 0; i < scope.associations_used; i++) {
        if (scope.associations[i].id == id)
            return &scope.associations[i];
    }
    return 0;
}

static Client *client_by_id(uint64_t id)
{
    for (unsigned i = 0; i < scope.clients_used; i++) {
        if (scope.clients[i].id == id)
            return &scope.clients[i];
    }
    return 0;
}

EXPORT int origin_arm(uint64_t epoch, unsigned expected)
{
    if (scope.active || epoch <= scope.epoch || !expected || expected > MAX_FLOWS)
        return 0;
    scope.epoch = epoch;
    scope.expected = expected;
    scope.clients_used = 0;
    scope.associations_used = 0;
    scope.invalid = 0;
    scope.active = 1;
    return 1;
}

EXPORT int origin_client(uint64_t epoch, uint64_t id, int protocol, Path origin)
{
    if (!accepts(epoch))
        return 0;
    if (!id || !protocol_valid(protocol) || !path_valid(origin) ||
        scope.clients_used == scope.expected)
        return reject();
    for (unsigned i = 0; i < scope.clients_used; i++) {
        Client *c = &scope.clients[i];
        if (c->id == id || (c->protocol == protocol && path_equal(c->origin, origin)))
            return reject();
    }
    scope.clients[scope.clients_used++] = (Client){id, origin, protocol, 0, 0};
    return 1;
}

EXPORT int origin_pcb(uint64_t epoch, uint64_t id, int protocol, Path origin)
{
    if (!accepts(epoch))
        return 0;
    if (!id || !protocol_valid(protocol) || !path_valid(origin) ||
        scope.associations_used == scope.expected)
        return reject();
    for (unsigned i = 0; i < scope.associations_used; i++) {
        Association *a = &scope.associations[i];
        if (a->id == id || (a->protocol == protocol && path_equal(a->origin, origin)))
            return reject();
    }
    scope.associations[scope.associations_used++] =
        (Association){id, origin, {0, 0, 0, 0}, protocol, protocol == TCP, 0, 0, 0};
    return 1;
}

EXPORT int origin_udp_frame(uint64_t epoch, uint64_t id, Path working)
{
    if (!accepts(epoch))
        return 0;
    Association *a = association_by_id(id);
    if (!a || a->protocol != UDP || a->retired || !path_equal(a->origin, working))
        return reject();
    a->usable_frame = 1;
    return 1;
}

EXPORT int origin_offer(uint64_t epoch, uint64_t id, Path control)
{
    if (!accepts(epoch))
        return 0;
    Association *a = association_by_id(id);
    if (!a || a->retired || path_valid(a->control) || !loopback(control))
        return reject();
    for (unsigned i = 0; i < scope.associations_used; i++) {
        if (path_equal(scope.associations[i].control, control))
            return reject();
    }
    a->control = control;
    return 1;
}

EXPORT int origin_peer(uint64_t epoch, uint64_t peer, int command, int authenticated, Path accepted)
{
    if (!accepts(epoch))
        return 0;
    if (!peer || !authenticated || !loopback(accepted) || (command != 1 && command != 5))
        return reject();
    Association *match = 0;
    for (unsigned i = 0; i < scope.associations_used; i++) {
        Association *a = &scope.associations[i];
        if (a->peer == peer)
            return reject();
        if (path_equal(a->control, reversed(accepted)))
            match = a;
    }
    if (!match || match->retired || match->peer || match->protocol != (command == 1 ? TCP : UDP))
        return reject();
    match->peer = peer;
    return 1;
}

EXPORT int origin_resolve(uint64_t epoch, uint64_t client_id, uint64_t peer)
{
    if (!accepts(epoch))
        return 0;
    Client *c = client_by_id(client_id);
    for (unsigned i = 0; c && i < scope.associations_used; i++) {
        Association *a = &scope.associations[i];
        if (peer && a->peer == peer && !c->closed && !a->retired && a->usable_frame &&
            a->protocol == c->protocol && path_equal(a->origin, c->origin)) {
            if (a->client || c->association)
                return reject();
            a->client = client_id;
            c->association = a->id;
            return 1;
        }
    }
    /* A caller may see incomplete records early; do not wait or infer identity. */
    return 0;
}

EXPORT int origin_retire(uint64_t epoch, uint64_t association_id)
{
    if (!accepts(epoch))
        return 0;
    Association *a = association_by_id(association_id);
    if (!a || a->retired)
        return reject();
    a->retired = 1;
    return 1;
}

EXPORT int origin_client_close(uint64_t epoch, uint64_t id)
{
    if (!accepts(epoch))
        return 0;
    Client *c = client_by_id(id);
    if (!c || c->closed)
        return reject();
    c->closed = 1;
    return 1;
}

EXPORT int origin_seal(uint64_t epoch, int clean)
{
    if (!scope.active || scope.epoch != epoch)
        return 0;
    scope.active = 0;
    if (!clean || scope.invalid || scope.clients_used != scope.expected ||
        scope.associations_used != scope.expected)
        return 0;
    for (unsigned i = 0; i < scope.clients_used; i++) {
        const Client *c = &scope.clients[i];
        if (!c->association || !c->closed || !scope.associations[i].retired)
            return 0;
    }
    return 1;
}

/* Basic reports completed directional I/O independently of eventual PCB retirement. */
EXPORT int origin_seal_basic(uint64_t epoch, int clean)
{
    if (!scope.active || scope.epoch != epoch)
        return 0;
    scope.active = 0;
    if (!clean || scope.invalid || scope.expected != 1 || scope.clients_used != 1)
        return 0;
    const Client *client = &scope.clients[0];
    if (client->protocol != TCP || !client->closed)
        return 0;
    if (!scope.associations_used)
        return 2;
    const Association *association = &scope.associations[0];
    return client->association == association->id && association->client == client->id &&
           association->peer != 0 ? 1 : 0;
}

/* The caller uses the returned identity once to attach both directions to its live lease. */
EXPORT uint64_t origin_bind_peer(uint64_t epoch, uint64_t peer)
{
    if (!accepts(epoch) || !peer)
        return 0;
    for (unsigned i = 0; i < scope.associations_used; i++) {
        const Association *a = &scope.associations[i];
        if (a->peer != peer || !a->usable_frame || a->retired || a->client)
            continue;
        for (unsigned j = 0; j < scope.clients_used; j++) {
            const Client *c = &scope.clients[j];
            if (c->protocol == a->protocol && path_equal(c->origin, a->origin) &&
                origin_resolve(epoch, c->id, peer))
                return c->id;
        }
    }
    return 0;
}
