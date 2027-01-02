
"""Test catalog publication on one established synthetic flow with a saturated observer."""
import json
from pathlib import Path
import sqlite3
import sys
import unittest
import weakref

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tests"))
from test_catalog_update_research import CatalogUpdateFixture
from catalog_snapshot_research import CatalogSession
from observation_async_research import OPERATIONS, trial


class CatalogHandoffProbe(CatalogUpdateFixture):
    def test_publication_fault_and_cutover_on_an_established_flow(self):
        session = CatalogSession(self.store)
        pinned = session.snapshot()
        retained = weakref.ref(pinned)
        candidate = self.store.prepare(self.source(2))
        with self.store.transaction() as db:
            db.execute("CREATE TRIGGER deny_probe BEFORE UPDATE ON state WHEN NEW.active=2 "
                       "BEGIN SELECT RAISE(ABORT, 'fixture publication fault'); END")
        transitions = []

        def observe(ordinal):
            if ordinal == OPERATIONS // 2:
                with self.assertRaises(sqlite3.IntegrityError):
                    session.activate(candidate)
                self.assertIs(session.snapshot(), pinned)
                self.assertEqual(self.store.status(), (1, 1, None))
                transitions.append({"ordinal": ordinal, "state": "rolled-back", "active": 1})
            elif ordinal == OPERATIONS // 2 + 1:
                with self.store.transaction() as db:
                    db.execute("DROP TRIGGER deny_probe")
                self.assertEqual(session.activate(candidate), 2)
                self.assertEqual(session.lookup("new.example").action, "block")
                transitions.append({"ordinal": ordinal, "state": "published", "active": 2})
            self.assertEqual(pinned.lookup("new.example").action, "allow")

        result = trial("saturated", 1, before_exchange=observe)
        self.assertEqual(result["verifiedExchanges"], OPERATIONS)
        self.assertGreater(result["dropped"], 0)
        self.assertEqual(result["conclusion"], "unknown")
        self.assertTrue(result["staleGenerationRejected"])
        self.assertEqual(session.lookup("new.example").action, "block")
        self.assertEqual(len(transitions), 2)
        del observe, pinned
        self.assertIsNone(retained())
        print(json.dumps({"scope": "research-catalog-cutover-during-established-loopback",
                          "transitions": transitions, "observation": result,
                          "pinnedOldViewReleased": True},indent=2))



class BlockedWriterProbe(CatalogUpdateFixture):
    def exercise_blocked_writer(self, *, abort):
        import os
        import socket
        import threading
        from concurrent.futures import ThreadPoolExecutor
        from contextlib import contextmanager
        from unittest.mock import patch
        from catalog_snapshot_research import prepare_index
        from observation_async_research import CAPACITY, loopback_pair

        session = CatalogSession(self.store)
        pinned = session.snapshot()
        retained = weakref.ref(pinned)
        candidate = self.store.prepare(self.source(2))
        entered, release = threading.Event(), threading.Event()
        phase = {"whileWriterBlocked": 0, "producerEof": False, "peerEof": False}
        before_fds = len(os.listdir("/proc/self/fd")) if sys.platform == "linux" else None
        before_threads = {t.ident for t in threading.enumerate()}
        future = None

        def gated_prepare(rules):
            entered.set()
            if not release.wait(5):
                raise TimeoutError("writer gate not released")
            if abort:
                raise RuntimeError("controlled publisher failure before commit")
            return prepare_index(rules)

        @contextmanager
        def peer_pair():
            with loopback_pair() as (client, peer):
                yield client, peer
                client.shutdown(socket.SHUT_WR)
                peer.shutdown(socket.SHUT_WR)
                phase["producerEof"] = client.recv(1) == b""
                phase["peerEof"] = peer.recv(1) == b""

        with patch("catalog_snapshot_research.prepare_index", side_effect=gated_prepare), ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="research-catalog-writer") as owner:
            def before_exchange(ordinal):
                nonlocal future
                if ordinal == 1:
                    future = owner.submit(session.activate, candidate)
                    self.assertTrue(entered.wait(5))
                self.assertFalse(future.done())
                self.assertFalse(release.is_set())
                self.assertIs(session.snapshot(), pinned)
                self.assertEqual(pinned.lookup("new.example").action, "allow")

            def after_exchange(_, _stamp):
                self.assertFalse(future.done())
                self.assertFalse(release.is_set())
                phase["whileWriterBlocked"] += 1

            try:
                result = trial("saturated", 1, before_exchange=before_exchange,
                               after_exchange=after_exchange, open_pair=peer_pair)
                self.assertEqual(phase, {"whileWriterBlocked": OPERATIONS, "producerEof": True, "peerEof": True})
                self.assertFalse(future.done())
                self.assertIs(session.snapshot(), pinned)
            finally:
                release.set()
            if abort:
                with self.assertRaisesRegex(RuntimeError, "controlled publisher failure"):
                    future.result(timeout=5)
                self.assertIs(session.snapshot(), pinned)
                self.assertEqual(self.store.status(), (1, 1, None))
            else:
                self.assertEqual(future.result(timeout=5), 2)
                self.assertEqual(self.store.status(), (2, 2, 1))
                self.assertEqual(session.lookup("new.example").action, "block")

        self.assertEqual(result["verifiedExchanges"], OPERATIONS)
        self.assertEqual(result["offered"], CAPACITY)
        self.assertEqual(result["dropped"], OPERATIONS - CAPACITY)
        self.assertEqual(result["quality"]["expected"], str(OPERATIONS))
        self.assertEqual(result["quality"]["denominator"], str(CAPACITY))
        self.assertEqual(result["quality"]["quality"], "partial")
        self.assertEqual(result["conclusion"], "unknown")
        self.assertTrue(result["staleGenerationRejected"])
        self.assertEqual({t.ident for t in threading.enumerate()}, before_threads)
        if before_fds is not None:
            self.assertEqual(len(os.listdir("/proc/self/fd")), before_fds)
        del before_exchange, pinned
        if not abort:
            self.assertIsNone(retained())
        print(json.dumps({"scope": "research-concurrent-catalog-writer",
                          "afterRelease": "publication-aborted" if abort else "published",
                          "phase": phase, "observation": result,
                          "threadsReturned": True, "fdCountRestored": before_fds is not None, "fdBaseline": before_fds,
                          "oldViewReleased": not abort}))

    def test_blocked_writer_publishes_only_after_traffic_and_observer_finish(self):
        self.exercise_blocked_writer(abort=False)

    def test_blocked_writer_failure_preserves_generation_and_releases_workers(self):
        self.exercise_blocked_writer(abort=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["--blocked-writer"]:
        suite = unittest.TestSuite([
            BlockedWriterProbe("test_blocked_writer_publishes_only_after_traffic_and_observer_finish"),
            BlockedWriterProbe("test_blocked_writer_failure_preserves_generation_and_releases_workers"),
        ])
    elif not sys.argv[1:]:
        suite = unittest.TestSuite([CatalogHandoffProbe("test_publication_fault_and_cutover_on_an_established_flow")])
    else:
        sys.exit("expected --blocked-writer or no argument")
    sys.exit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
