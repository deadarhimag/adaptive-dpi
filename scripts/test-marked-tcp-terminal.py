"""Синтетические проверки связи, без серверов или сетевых вызовов."""
from pathlib import Path
import runpy
import unittest
import uuid

verify = runpy.run_path(str(Path(__file__).with_name("check-marked-tcp-terminal.py")))["correlate"]
RUN = "00000000-0000-0000-0000-000000000001"
SESSION = "00000000-0000-0000-0000-000000000002"


class MarkedTerminalTest(unittest.TestCase):
    def setUp(self):
        self.stop = f"Load7 terminal: run={RUN} session={SESSION} phaseSlot=9 stage=STOP startedAtMs=12 completedAtMs=14"
        self.operation = (f"Load7 terminal: run={RUN} session={SESSION} phaseSlot=9 attemptSlot=65 beganAtMs=3 "
                          "stage=READ received=UNKNOWN error=SocketException resetObserved=true observedAtMs=9")
        self.tail = f"Load7 terminal: run={RUN} stage=TRACE_END workers=TERMINATED records=2"
        self.host = (f"Repeated TCP terminal: socket=1 run={RUN} handlerEntryNs=300 phaseSlot=9 attemptSlot=65 "
                     "readCapped=5 echoed=5 result=eof handlerEndedNs=500 serverCleanupReturnedNs=501")
        self.seal = f"Repeated TCP terminal end: run={RUN} records=1"

    def run_check(self, operation=None, stop=None, tail=None, host=None, seal=None):
        return verify("\n".join((operation or self.operation,stop or self.stop,tail or self.tail)),
                      "\n".join((self.host if host is None else host,self.seal if seal is None else seal)),RUN,65)

    def test_client_trace_end_must_be_unique(self):
        fixture = "\n".join((self.host, self.seal))
        damaged = "\n".join((self.operation, self.stop, self.tail,
                             self.tail.replace("records=2", "records=3")))
        self.assertEqual(verify(damaged, fixture, RUN, 65)["status"], "UNKNOWN")
        self.assertEqual(self.run_check()["status"], "PAIRED")


if __name__=="__main__":
    unittest.main(verbosity=2)
