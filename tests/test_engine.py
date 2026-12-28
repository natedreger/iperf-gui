import json

import pytest

from iperf_gui.engine import (Engine, Error, Final, JsonParser, Parser, Sample, ServerReady, TestConfig,
                              client_args, explain)

ENGINE = Engine("iperf3", "3.22", "--forceflush --connect-timeout --bidir")


def feed(parser, text):
    return [e for line in text.splitlines() for e in parser.feed(line)]


def test_tcp_upload():
    ev = feed(Parser(), """\
[  5] local 10.0.0.1 port 40000 connected to 10.0.0.2 port 5201
[ ID] Interval           Transfer     Bitrate         Retr  Cwnd
[  5]   0.00-1.00   sec   112 MBytes  941000 Kbits/sec    3    895 KBytes
[  5]   1.00-1.02   sec  4.25 MBytes  19800 Kbits/sec    0    895 KBytes
[  5]   0.00-1.02   sec   112 MBytes  941000 Kbits/sec    3             sender
[  5]   0.00-1.02   sec   110 MBytes  930000 Kbits/sec                  receiver""")
    assert [type(e) for e in ev] == [Sample, Final, Final]
    assert (ev[0].direction, ev[0].bps, ev[0].retransmits) == ("tx", 941e6, 3)
    assert ev[1].retransmits == 3 and ev[2].bps == 930e6


def test_parallel_bidir_uses_sums_only():
    conn = "\n".join(f"[ {i}] local a port 1 connected to b port 2" for i in (5, 7, 9, 11))
    ev = feed(Parser(), conn + """
[  5][TX-C]   0.00-1.00   sec  1.53 GBytes  100 Kbits/sec    0    895 KBytes
[SUM][TX-C]   0.00-1.00   sec  3.24 GBytes  200 Kbits/sec    5
[  9][RX-C]   0.00-1.00   sec  1.88 GBytes  300 Kbits/sec
[SUM][RX-C]   0.00-1.00   sec  3.88 GBytes  600 Kbits/sec""")
    assert [(e.direction, e.bps) for e in ev] == [("tx", 2e5), ("rx", 6e5)]


def test_udp_loss_and_server_direction():
    ev = feed(Parser(server=True), """\
Accepted connection from 10.0.0.9, port 48538
[  5] local a port 1 connected to b port 2
[ ID] Interval           Transfer     Bitrate         Jitter    Lost/Total Datagrams
[  5]   0.00-1.00   sec  5.97 MBytes  50064 Kbits/sec  0.015 ms  5/200 (2.5%)
[  5]   0.00-1.00   sec  5.97 MBytes  50064 Kbits/sec  0.026 ms  5/200 (2.5%)  receiver
Server listening on 5201 (test #2)""")
    assert ev[0].peer == "10.0.0.9"
    assert (ev[1].direction, ev[1].loss_pct, ev[2].jitter_ms) == ("rx", 2.5, 0.026)
    assert isinstance(ev[-1], ServerReady)


def test_omitted_and_scan_noise_are_ignored():
    p = Parser()
    assert feed(p, "[  5]   0.00-1.00   sec  1 MBytes  8 Kbits/sec    0   8 KBytes       (omitted)\n"
                   "iperf3: error - unable to receive cookie at server: whatever") == []
    assert isinstance(p.feed("iperf3: error - unable to connect to server: Connection refused")[0], Error)


def test_client_args():
    a = client_args(TestConfig("host", udp=True, mbps=100, direction="both", streams=4, extra="-w 512K"), ENGINE)
    assert a[:4] == ["-c", "host", "-p", "5201"]
    for x in ("-u", "100M", "--bidir", "512K"):
        assert x in a


@pytest.mark.parametrize("bad", [
    dict(host=""), dict(host="-s"), dict(host="a b"), dict(host="h", extra="--json"),
    dict(host="h", extra="-J"), dict(host="h", extra="-p99"), dict(host="h", extra="--logfile=x"),
    dict(host="h", extra='"open')])
def test_bad_input_is_refused(bad):
    with pytest.raises(ValueError):
        client_args(TestConfig(**bad), ENGINE)


def test_explain():
    assert "Nothing is listening" in explain("... Connection refused", "h")
    assert explain("something new") == "something new"


def test_json_server_output():
    p = JsonParser()
    assert p.feed('{"event":"end","data":{}}') == []
    total = dict(start=0, end=1.0, seconds=1.0, bytes=1000, bits_per_second=8000, omitted=False)

    def say(event, **data):
        line = json.dumps(dict(event=event, data=data))
        assert p.describe(line) is not None
        return p.feed(line)
    test = dict(protocol="TCP", num_streams=3, reverse=1, bidir=0)
    assert say("start", accepted_connection=dict(host="10.0.0.9"), test_start=test)[0].peer == "10.0.0.9"
    assert say("interval", sum=dict(total, sender=True))[0].direction == "tx"
    assert say("interval", sum=dict(total, seconds=0.01, sender=True)) == []
    assert say("interval", sum=dict(total, omitted=True, sender=True)) == []
    final, ready = say("end", streams=[1], sum_sent=dict(total), sum_received=dict(total, bytes=0))
    assert (final.direction, final.measured_by, final.bytes) == ("tx", "sender", 1000)
    assert isinstance(ready, ServerReady)
    say("start", accepted_connection=dict(host="h"), test_start=dict(test, bidir=1))
    both = say("interval", sum=dict(total, sender=False, jitter_ms=0.5, lost_percent=2),
               sum_bidir_reverse=dict(total, sender=True))
    assert [e.direction for e in both] == ["rx", "tx"] and both[0].loss_pct == 2
    assert [type(e) for e in say("end")] == [ServerReady]       # cut off: no summary
    assert p.feed("warning: something") == [] and p.describe("warning: x") == ["warning: x"]
    assert p.feed('{"event":"error","data":"unable to receive cookie at server: x"}') == []
    assert isinstance(p.feed('{"event":"error","data":"unable to start listener"}')[0], Error)
