import json
import unittest
from unittest.mock import Mock

import classify as c
from fixture import PAYLOAD, serve_exchange


TEST = "a"*64
CLIENT = "c"*64
RELAY = "d"*64


def sample(session, phase, payload=0, opens=0):
    closed = phase == "after_stop"
    stats = dict(sent=payload, received=payload, openedTcp=opens, openedUdp=0, activeTcp=0, activeUdp=0, pending=0)
    return dict(event="sample", session=session, phase=phase, tcpOnly=True, sameGeneration=True, ownerActive=not closed,
                sameRelayOwner=True, physicalNetworkStillPresent=True, publisherGuarded=True,
                afterIo=phase != "baseline", atDeadline=False, liveMatchedInTime=False, drainVerified=closed,
                distinctFromFirst=session==2, raw=stats, finalRaw=dict(stats) if closed else None,
                published=dict(stats,generation="same",tunSent=opens,tunReceived=opens,
                               running=not closed,finalized=closed,connections=0))


def records(success=False):
    first=[sample(1,p) for p in ("baseline","after_tcp","before_stop","after_stop")]
    second=sample(2,"baseline")
    network=[dict(event="socket_network", phase=p, attempt=1, mode="ORDINARY", stableRead=True,
                  sameRunningGeneration=True) for p in ("before_create","before_connect")]
    echo=dict(event="echo",session=2,client=CLIENT,relay=RELAY,candidateCount=1,matched=True)
    observed=5 if success else 0
    after=sample(2,"after_tcp",observed,1)
    after.update(liveMatchedInTime=success,atDeadline=not success)
    stop=sample(2,"before_stop",observed,1)
    final=sample(2,"after_stop",observed,1)
    stop["tcpOnly"]=final["tcpOnly"]=not success
    relay=dict(event="relay_capture",session=2,complete=True,prepares=1,foreignRows=0,sameGeneration=True,
               firstReads=1,outcomes=1,sent=5,received=5,ioCompleted=True)
    return first+[second,*network,echo,after]+([relay,stop,final] if success else [stop,final,relay])


def fixture():
    return [dict(event="ready",port=39061,timeNs=0),
            dict(event="start",connection=1,fingerprint=RELAY,timeNs=1),
            dict(event="end",connection=1,fingerprint=RELAY,timeNs=2,matched=True,rx=5,tx=5,eof=True),
            dict(event="stopped",accepts=1,timeNs=3)]


def transcript(rows,success=False,late_first_closed=False):
    def status(code):
        return [f"INSTRUMENTATION_STATUS: {key}={value}" for key,value in
                dict(id="AndroidJUnitRunner",current=1,numtests=1,test=c.METHOD,**{"class":c.SUITE}).items()]+[
                    f"INSTRUMENTATION_STATUS_CODE: {code}"]
    def progress(markers):
        return [line for p in markers for line in ("INSTRUMENTATION_STATUS: transportProgress="+p,"INSTRUMENTATION_STATUS_CODE: 2")]
    lines=status(1)
    for i,row in enumerate(rows):
        lines+=[c.PREFIX+json.dumps(dict(row,ms=i*5)),"INSTRUMENTATION_STATUS_CODE: 2"]
        if row.get("session")==1 and row.get("phase")=="before_stop":
            lines+=progress(c.PROGRESS[:3])
        if row.get("phase")=="after_stop" and row.get("session")==1 and not late_first_closed:
            lines+=progress(c.PROGRESS[3:4])
        if late_first_closed and row.get("session")==2 and row.get("phase")=="baseline":
            lines+=progress(c.PROGRESS[3:4])
        if success and row.get("session")==2 and row.get("phase")=="after_tcp":
            lines+=progress(c.PROGRESS[4:5])
        if success and row.get("session")==2 and row.get("phase")=="after_stop":
            lines+=progress(c.PROGRESS[5:])
    return ("\n".join(lines+status(0 if success else -2)+["INSTRUMENTATION_RESULT: stream="]+(
        ["OK (1 test)"] if success else ["FAILURES!!!","Tests run: 1,  Failures: 1"])+["INSTRUMENTATION_CODE: -1"])+"\n").encode()


def evaluate(rows=None,host=None,success=False,text=None,receipt_overrides=None):
    if rows is None:
        rows=records(success)
    text=transcript(rows,success) if text is None else text
    data="\n".join(json.dumps(r) for r in (fixture() if host is None else host)).encode()
    receipt=dict(appSha256=c.APP,androidTestSha256=TEST,appSigner=c.SIGNER,androidTestSigner=c.SIGNER,
                 instrumentationSha256=c.sha(text),fixtureSha256=c.sha(data),adbExit=0,
                 restorationConfirmed=True,appSha256After=c.APP,androidTestSha256After=TEST)
    receipt.update(receipt_overrides or {})
    return c.analyze(text,data,receipt,TEST)


def target(rows,event,phase=None):
    return next(row for row in rows if row.get("session")==2 and row["event"]==event
                and (phase is None or row.get("phase")==phase))


class Attribution(unittest.TestCase):
    def test_scoped_raw_failure(self):
        result=evaluate()
        self.assertEqual((result["method"],result["path"],result["live"]),("FAIL","RELAY_CONFIRMED","C_RAW_ACCOUNTING"))

    def test_scoped_publication_failure(self):
        rows=records()
        target(rows,"sample","after_tcp")["raw"].update(sent=5,received=5)
        self.assertEqual(evaluate(rows)["live"],"C_LIVE_PUBLICATION")

    def test_scoped_owner_mismatch(self):
        rows=records()
        for p in ("baseline","after_tcp"):
            s=target(rows,"sample",p)
            s.update(sameRelayOwner=False,relayRaw=s["raw"].copy())
        self.assertEqual(evaluate(rows)["live"],"B_OWNER_MISMATCH")
        target(rows,"sample","after_tcp").pop("relayRaw")
        self.assertEqual(evaluate(rows)["live"],"UNRESOLVED")

    def test_full_success_live_only_when_other_protocols_follow(self):
        result=evaluate(success=True)
        self.assertEqual((result["method"],result["live"],result["final"]),("PASS","EVIDENCE_MATCH","UNRESOLVED"))

    def test_finalization_and_stale_final_publication_separate(self):
        for phase in ("raw","finalRaw","published"):
            rows=records()
            target(rows,"sample","before_stop")["raw"].update(sent=5,received=5)
            final=target(rows,"sample","after_stop")
            for key in ("raw","finalRaw","published"):
                final[key].update(sent=0 if key==phase else 5,received=0 if key==phase else 5)
            with self.subTest(phase=phase):
                self.assertEqual(evaluate(rows)["final"],"C_FINAL_PUBLICATION" if phase=="published" else "C_RAW_FINALIZATION")

    def test_direct_and_conflicting_relay(self):
        rows=records()
        e=target(rows,"echo")
        e.update(client=RELAY,relay=None,candidateCount=0)
        cap=target(rows,"relay_capture")
        cap.update(prepares=0,firstReads=0,outcomes=0,sent=None,received=None,ioCompleted=None)
        self.assertEqual(evaluate(rows)["path"],"A_DIRECT")
        cap["firstReads"]=1
        self.assertEqual(evaluate(rows)["path"],"UNRESOLVED")
        cap["firstReads"]=0
        target(rows,"sample","baseline")["sameGeneration"]=False
        self.assertEqual(evaluate(rows)["path"],"UNRESOLVED")

    def test_forged_and_missing_receiving_evidence(self):
        for field,value in (("fingerprint",CLIENT),("rx",4),("tx",4),("eof",False),("matched",False),("timeNs",0)):
            host=fixture()
            host[2][field]=value
            with self.subTest(field=field):
                self.assertEqual(evaluate(host=host)["path"],"UNRESOLVED")
        for host in (fixture()[:-1],fixture()[1:],fixture()[:2]+fixture()[1:]):
            self.assertEqual(evaluate(host=host)["path"],"UNRESOLVED")

    def test_uncertain_capture_or_generation(self):
        for field,value in (("foreignRows",1),("foreignRows",False),("prepares",2),("firstReads",0),
                            ("outcomes",2),("complete",False),("sameGeneration",False),("ioCompleted",False)):
            rows=records()
            target(rows,"relay_capture")[field]=value
            with self.subTest(field=field):
                self.assertEqual(evaluate(rows)["path"],"UNRESOLVED")
        for field in ("distinctFromFirst","sameGeneration"):
            rows=records()
            target(rows,"sample","baseline")[field]=False
            self.assertEqual(evaluate(rows)["path"],"UNRESOLVED")

    def test_active_baseline_and_extra_opens_block_localization(self):
        for key in ("activeTcp","activeUdp","pending"):
            rows=records()
            target(rows,"sample","baseline")["raw"][key]=1
            self.assertEqual(evaluate(rows)["live"],"UNRESOLVED")
        for key,value in (("openedTcp",0),("openedTcp",2),("openedUdp",1)):
            rows=records()
            target(rows,"sample","after_tcp")["raw"][key]=value
            self.assertEqual(evaluate(rows)["live"],"UNRESOLVED")

    def test_premature_observation_missing_owner_or_network(self):
        for field in ("afterIo","atDeadline","publisherGuarded","ownerActive","physicalNetworkStillPresent","tcpOnly"):
            rows=records()
            target(rows,"sample","after_tcp")[field]=False
            with self.subTest(field=field):
                self.assertEqual(evaluate(rows)["live"],"UNRESOLVED")

    def test_wrong_protocol_order_and_outcome(self):
        self.assertEqual(evaluate(text=transcript(records(),late_first_closed=True))["path"],"UNRESOLVED")
        self.assertEqual(evaluate(text=transcript(records(),success=True))["path"],"UNRESOLVED")
        early = evaluate(text=transcript([]))
        self.assertEqual((early["method"],early["path"]),("FAIL","UNRESOLVED"))
        with self.assertRaises(ValueError):
            evaluate(text=transcript(records()).replace(b"FAILURES!!!",b"OK (1 test)"))
        rows=records()
        rows.insert(3,rows.pop(7))
        self.assertEqual(evaluate(rows)["path"],"UNRESOLVED")

    def test_incomplete_or_wrong_pins(self):
        for field in ("appSha256","androidTestSha256","appSigner","androidTestSigner","instrumentationSha256","fixtureSha256","adbExit"):
            with self.subTest(field=field),self.assertRaises(ValueError):
                evaluate(receipt_overrides={field:None})

    def test_final_requires_restoration_isolated_window_and_completed_io(self):
        for field in ("restorationConfirmed","androidTestSha256After","appSha256After"):
            self.assertEqual(evaluate(receipt_overrides={field:None})["final"],"UNRESOLVED")
        for phase,field in (("before_stop","tcpOnly"),("after_stop","drainVerified"),("before_stop","afterIo")):
            rows=records()
            target(rows,"sample",phase)[field]=False
            self.assertEqual(evaluate(rows)["final"],"UNRESOLVED")

    def test_receiver_fragmentation_and_eof(self):
        for chunks,expected in (([PAYLOAD[:2],PAYLOAD[2:],b""],True),([b"abcde"],False),
                                ([PAYLOAD,b"x"],False),([b"ab",b""],False)):
            connection=Mock()
            connection.recv.side_effect=chunks
            result=serve_exchange(connection)
            self.assertEqual(result["matched"],expected)
            if result["tx"]==5:
                connection.sendall.assert_called_once_with(PAYLOAD)
            else:
                connection.sendall.assert_not_called()


if __name__=="__main__":
    unittest.main()
