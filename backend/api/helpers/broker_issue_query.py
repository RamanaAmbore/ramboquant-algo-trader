"""SQL for the daily broker-issue aggregation (GAP-50, #25).

`event_ts` is timestamptz: a bare `::date` cast uses the DB session time
zone, which can differ from the IST `target_date` the aggregation is keyed
on. The day basis is pinned to Asia/Kolkata explicitly.
"""
AGGREGATE_SQL = """
    SELECT broker_id, account, event_type, COUNT(*) AS cnt
    FROM broker_connection_events
    WHERE event_type IN ('auth_fail','fetch_fail','circuit_open','rotation_detected')
      AND (event_ts AT TIME ZONE 'Asia/Kolkata')::date = :target_date
    GROUP BY broker_id, account, event_type
"""
