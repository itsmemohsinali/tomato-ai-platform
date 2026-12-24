import orjson

from tomato_common.traces import CacheStatus, TraceEvent


def test_event_written_before_the_cache_existed_still_decodes() -> None:
    old_event = orjson.dumps(
        {
            "trace_id": "t-1",
            "ts": "2026-12-24T10:00:00Z",
            "org_id": "org-1",
            "team_id": "team-1",
            "key_id": "key-1",
            "route": "default",
            "latency_ms": 100,
            "status_code": 200,
        }
    )

    event = TraceEvent.decode(old_event)

    assert (event.cache, event.saved_micro_inr) == (CacheStatus.MISS, 0)


def test_cache_fields_survive_encoding() -> None:
    event = TraceEvent.decode(
        orjson.dumps(
            {
                "trace_id": "t-2",
                "ts": "2026-12-24T10:00:00Z",
                "org_id": "org-1",
                "team_id": "team-1",
                "key_id": "key-1",
                "route": "default",
                "latency_ms": 2,
                "status_code": 200,
                "cache": "exact",
                "saved_micro_inr": 13,
            }
        )
    )

    assert TraceEvent.decode(event.encode()) == event
    assert event.cache is CacheStatus.EXACT
