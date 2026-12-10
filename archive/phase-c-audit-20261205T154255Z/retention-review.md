# Counter history retention assessment
Policy: timestamp-based rolling 8-day cutoff, verified in collector code.
```
day_utc     samples  first_utc            last_utc
----------  -------  -------------------  -------------------
2026-12-04  533      2026-12-04 15:02:00  2026-12-04 23:59:00
2026-12-05  931      2026-12-05 00:00:00  2026-12-05 15:42:00
```
This report observes current data only. Mark retention PASS only after at least eight days of live collection and verifying expired rows were removed.
