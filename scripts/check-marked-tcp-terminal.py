"""Сводит завершённые терминальные журналы собственного маркированного теста."""
import argparse
import json
from pathlib import Path
import re
import uuid

CLIENT = "Load7 terminal: "
HOST = "Repeated TCP terminal: "
HOST_END = "Repeated TCP terminal end: "


def records(text, prefix):
    for line in text.splitlines():
        count = line.count(prefix)
        if not count:
            continue
        if count != 1:
            raise ValueError("Повреждённая строка трассы")
        fields = [field.split("=", 1) for field in line.split(prefix, 1)[1].split()]
        row = dict(fields)
        if len(row) != len(fields):
            raise ValueError("Повтор поля")
        yield row


def canonical(value):
    return str(uuid.UUID(value)) == value


def uint(value):
    if re.fullmatch(r"[0-9]+", value) is None:
        raise ValueError("Отсутствует целое наблюдаемое значение")
    return int(value)


def correlate(android, fixture, run, attempt):
    unknown = {"status": "UNKNOWN", "initiator": "UNKNOWN"}
    try:
        if not canonical(run) or type(attempt) is not int or attempt not in {
            (worker << 4) + exchange for worker in range(1, 5) for exchange in range(1, 4)
        }:
            return unknown
        client = list(records(android, CLIENT))
        hosts = list(records(fixture, HOST))
        ends = list(records(fixture, HOST_END))
        if not client or len(ends) != 1 or any(row["run"] != run for row in client + hosts + ends):
            return unknown
        end = client.pop()
        if any(row["stage"] == "TRACE_END" for row in client):
            return unknown
        if (end["stage"],end["workers"],uint(end["records"])) != ("TRACE_END","TERMINATED",len(client)):
            return unknown
        if (uint(ends[0]["records"]) != len(hosts) or
                sorted(uint(row["socket"]) for row in hosts) != list(range(1,len(hosts)+1))):
            return unknown
        if fixture.rfind(HOST) > fixture.rfind(HOST_END):
            return unknown
        key = ("9",str(attempt))
        keyed = lambda rows: [row for row in rows if (row.get("phaseSlot"),row.get("attemptSlot")) == key]
        [peer] = keyed(hosts)
        [attempt_row] = keyed(client)
        [stop] = [row for row in client if row["stage"]=="STOP" and row["phaseSlot"]==key[0]]
        session = attempt_row["session"]
        if not canonical(session) or stop["session"]!=session:
            return unknown
        stage = attempt_row["stage"]
        client_last = {"CONNECT":"UNKNOWN","WRITE":"connect-returned","READ":"write-returned",
                       "VERIFIED":"exact-echo"}[stage]
        if stage=="VERIFIED":
            if (uint(attempt_row["sent"]),uint(attempt_row["received"]))!=(5,5):
                return unknown
            outcome = "exact-echo"
        else:
            error = attempt_row["error"]
            outcome = {"SocketTimeoutException":"timeout","EOFException":"eof"}.get(error,error)
            if error=="SocketException" and attempt_row["resetObserved"]=="true":
                outcome = "reset-observed"
        begin, terminal = (uint(attempt_row[name]) for name in ("beganAtMs","observedAtMs"))
        stop_at, stop_end = (uint(stop[name]) for name in ("startedAtMs","completedAtMs"))
        if begin>terminal or stop_at>stop_end:
            return unknown
        accepted, ended, cleaned = (uint(peer[name]) for name in
                                     ("handlerEntryNs","handlerEndedNs","serverCleanupReturnedNs"))
        read, sent = (uint(peer[name]) for name in ("readCapped","echoed"))
        if not accepted<=ended<=cleaned or read!=5 or not 0<=sent<=read:
            return unknown
        host_outcome = peer["result"]
        if re.fullmatch(r"eof|(?:recv|sendall)_[A-Za-z][A-Za-z0-9_]*",host_outcome) is None:
            return unknown
        return {
            "status":"PAIRED","session":session,"phaseSlot":9,"attemptSlot":attempt,
            "fixtureSocket":uint(peer["socket"]),"clientLastConfirmed":client_last,
            "clientFirstFailure":None if stage=="VERIFIED" else stage,"clientOutcome":outcome,
            "clientVsStop":"before" if terminal<stop_at else "after" if terminal>stop_at else "UNKNOWN",
            "hostMarkerReadBytes":read,"hostEchoCompletedBytes":sent,"hostOutcome":host_outcome,
            "hostVsStop":"UNKNOWN","initiator":"UNKNOWN",
        }
    except (AttributeError,KeyError,TypeError,ValueError):
        return unknown


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("android",type=Path)
    parser.add_argument("fixture",type=Path)
    parser.add_argument("run")
    parser.add_argument("attempt",type=int)
    args = parser.parse_args()
    print(json.dumps(correlate(args.android.read_text(encoding="utf-8-sig"),
                               args.fixture.read_text(encoding="utf-8-sig"),args.run,args.attempt),
                     indent=2,ensure_ascii=False))


if __name__=="__main__":
    main()
