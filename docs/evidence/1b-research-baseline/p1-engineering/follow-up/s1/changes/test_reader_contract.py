"""Offline: execute the real trace parser on synthetic Android and fixture text."""
import argparse
import importlib.util
import inspect
import json
from pathlib import Path
import tempfile
import unittest
from uuid import UUID

parser = argparse.ArgumentParser()
parser.add_argument("parser", type=Path)
opts = parser.parse_args()
spec = importlib.util.spec_from_file_location("candidate_qwen", opts.parser)
avd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(avd)

def inputs(result="verified", size=5, *, full=True, late=False, lose_finish=False, relay_read=5,
           omit_relay=False, repeated=False, sid_swap=False):
    app, host = [], []
    groups = list(avd.TCP_GROUPS.items())
    for n, (label, attempts) in enumerate(groups if full else groups[:1], 1):
        session = str(UUID(int=n))
        stop = f" ExtendedTunTest: RESOURCE session={label} id={session} status=stopping"
        if late: app.append(stop)
        for i in attempts:
            prefix = f" TunTransportTest: TCP_TRACE session={session} attempt={i} "
            terminal = result if full or i == 3 else "verified"
            for phase,outcome,received in (("connect","start",0),("connect","ok",0),("write","ok",0),("read",terminal,size)):
                app.append(prefix+f"phase={phase} result={outcome} received={received}")
            if repeated: app.append(app[-1])
            prefix = f" ExtendedTunTest: TCP_RELAY session={str(UUID(int=n+1)) if sid_swap else session} attempt={i} "
            if not omit_relay:
                app.extend([prefix+"phase=first-read bytes=5",prefix+f"phase=outcome stage=EXCHANGED sent=5 read={relay_read} connectMs=1 category=null code=null errno=null operation=null"])
            rows=[("handler-start",0,0),("first-read",5,0),("finish",5,5)]
            for seq,(event,rx,tx) in enumerate(rows):
                if event=="finish" and lose_finish: continue
                host.append("TCP_EVENT "+json.dumps(dict(fixture="echo",attempt=i,connection=i+1,event=event,
                    monotonicNs=seq+1,received=rx,payloadReceived=rx,sent=tx,error=None,errno=None)))
        if not late: app.append(stop)
    return "\n".join(app), "\n".join(host)

def run(logs, verdict="passed", *, strict=True):
    with tempfile.TemporaryDirectory() as tmp:
        path=Path(tmp)
        (path/(avd.TCP_TRACE_METHOD+"-android.log")).write_text(logs[0],encoding="utf-8")
        (path/"fixture.log").write_text(logs[1],encoding="utf-8")
        # For the red control the accepted parent has no reader-profile parameter.
        supported = "verified_reader" in inspect.signature(avd.collect_tcp_trace).parameters
        return avd.collect_tcp_trace(path,verdict,**({"verified_reader":strict} if supported else {}))

class ReaderContract(unittest.TestCase):
    def test_exact_echo_128(self):
        r=run(inputs())
        self.assertEqual(r["status"],"observed")
        self.assertTrue(all(x.get("clientPayload")=="verified" for x in r["attempts"].values()))

    def test_length_only_rejected_for_current_reader(self):
        self.assertEqual(run(inputs("ok"))["status"],"incomplete")

    def test_historical_reader_keeps_original_length_semantics(self):
        r=run(inputs("ok"),strict=False)
        self.assertEqual(r["status"],"observed")
        self.assertNotIn("clientPayload",r["attempts"]["0"])

    def test_full_length_wrong_payload_is_a_client_failure(self):
        r=run(inputs("PayloadMismatch",full=False),"failed")
        self.assertEqual(r["status"],"observed")
        self.assertEqual(r["attempts"]["3"]["clientPayload"],"mismatch")
        self.assertTrue(r["confirmedClientFailure"])

    def test_mismatch_never_certifies_pass(self):
        self.assertNotEqual(run(inputs("PayloadMismatch"))["status"],"observed")

    def test_late_mismatch_does_not_prove_pre_stop_failure(self):
        r=run(inputs("PayloadMismatch",full=False,late=True),"failed")
        self.assertFalse(r.get("confirmedClientFailure"))

    def test_other_phase_failure_is_not_tcp_failure(self):
        r=run(inputs(),"failed")
        self.assertEqual(r["status"],"incomplete")
        self.assertFalse(r["confirmedClientFailure"])

    def test_unidentified_producer_is_incomplete(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            self.assertEqual(avd.collect_current_tcp_trace(root,"failed",root,False)["status"],"incomplete")
            producer=root/avd.VERIFIED_READER_PATH
            producer.parent.mkdir(parents=True)
            producer.write_bytes(b"unknown producer")
            self.assertEqual(avd.collect_current_tcp_trace(root,"passed",root,True)["problem"],"reader-identity-unconfirmed")

    def test_completeness_and_identity_controls(self):
        for mutation in [dict(size=4),dict(lose_finish=True),dict(relay_read=4),dict(sid_swap=True),
                         dict(omit_relay=True),dict(repeated=True)]:
            with self.subTest(mutation=mutation):
                self.assertNotEqual(run(inputs(**mutation))["status"],"observed")

if __name__=="__main__":
    unittest.main(argv=["unittest"],verbosity=2)
