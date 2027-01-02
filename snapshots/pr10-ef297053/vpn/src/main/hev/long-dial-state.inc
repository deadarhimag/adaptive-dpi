#ifdef ADAPTIVE_TEST_HOOKS

/* IPv4 LONG_TCP prototype. One owner serializes the API. IDs are local only. */
typedef uint64_t Id;
typedef struct { Id from, from_port, to, to_port; } Flow;
enum Result { UNKNOWN, SOCKET_CREATED, SOCKET_LIMIT, AMBIGUOUS };
static struct {
    Id generation, pcb_session, peer;
    int armed, offered, retired;
    Flow original, socks;
    enum Result result;
} state;
static int equal(Flow a, Flow b) {
    return a.from==b.from && a.from_port==b.from_port && a.to==b.to && a.to_port==b.to_port;
}
static int active(Id gen) { return state.armed && state.generation==gen; }
static int arm(Id gen, Id source, Id port, Id target) {
    if (state.armed || gen<=state.generation || !source || !port || port>65535 || !target) return 0;
    state.generation=gen;
    state.armed=1;
    state.original=(Flow){source,port,target,39055};
    return 1;
}
/* TCP construct: copy the PCB tuple before any yield. */
static int stamp(Id gen, Id session, Id source, Id port, Id target, Id destination_port) {
    if (!active(gen) || !session || !equal(state.original,(Flow){source,port,target,destination_port})) return 0;
    if (state.pcb_session) { state.result=AMBIGUOUS; return 0; }
    state.pcb_session=session;
    return 1;
}
/* Same TCP object: getsockname/getpeername of connected fd before SOCKS handshake. */
static int offer(Id gen, Id session, Id local, Id lp, Id remote, Id rp) {
    if (!active(gen) || !session || state.pcb_session!=session || state.retired ||
        state.result==AMBIGUOUS || !local || !lp || !remote || !rp) return 0;
    if (state.offered) { state.result=AMBIGUOUS; return 0; }
    state.socks=(Flow){local,lp,remote,rp};
    state.offered=1;
    return 1;
}
/* Relay: an authenticated CONNECT belonging to this live, non-reused Peer serial. */
static int claim(Id gen, Id peer, int connect, Id local, Id lp, Id remote, Id rp, Id target, Id dp) {
    if (!active(gen) || !peer || !connect || !state.offered || state.retired ||
        state.result==AMBIGUOUS || !equal(state.socks,(Flow){remote,rp,local,lp}) ||
        target!=state.original.to || dp!=state.original.to_port) return 0;
    if (state.peer) { state.result=AMBIGUOUS; return 0; }
    state.peer=peer;
    return 1;
}
/* Emit only an actual lease reservation decision for this peer. */
static void decide(Id gen, Id peer, enum Result result) {
    if (!active(gen) || !peer || state.peer!=peer || state.retired ||
        state.result==AMBIGUOUS || (result!=SOCKET_CREATED && result!=SOCKET_LIMIT)) return;
    state.result=state.result==UNKNOWN ? result : AMBIGUOUS;
}
static void retire(Id gen, Id native_session, Id peer) {
    if (active(gen) && ((native_session && state.pcb_session==native_session) ||
                        (peer && state.peer==peer))) state.retired=1;
}
static int finish(Id gen) {
    if (!active(gen)) return UNKNOWN;
    enum Result result=state.result;
    state.armed=state.offered=state.retired=0;
    state.peer=state.pcb_session=0;
    state.result=UNKNOWN;
    state.original=state.socks=(Flow){0};
    return result;
}

#endif
