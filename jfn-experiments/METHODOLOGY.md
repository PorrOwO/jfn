# Experimental methodology and metric definitions

## Scope and comparison

The three questions are end-to-end upload/invocation latency, executed-version
visibility, and JFN application behavior through a 2+1 store partition.
Backends are etcd (strong-consistency images) and CouchDB (eventual-consistency
images). Networks are the libvirt LAN and the existing Kollaps three-region
topology. Each definitive test/backend/network configuration has three
independent repetitions; reports retain run-level percentiles. Pilot overrides
in `config.json` are only validation workloads, not sample-size claims.

Worker `i` uses only store member `i`; no fallback. The host Locust client is
outside Kollaps. nginx runs on manager `.10` in Europe. RTT targets are 4 ms
within a region, 74 ms EU–NA, 244 ms EU–AP and 164 ms NA–AP. Kollaps RTTs
are measured **again before every test**, not inferred from its XML.

Runner-only execution is enforced by identical deployment thresholds of
1,000,000 calls for promotion and per runner, well beyond the bounded workload;
each test checks that no Singleton container exists before and after. The
application code, etcd settings and CouchDB quorum settings are unchanged.

## Raw event fields and units

`events.jsonl` is authoritative: `utc` is the client UTC event-recording time;
`start_ns` and `end_ns` are host `time.monotonic_ns()` (never compare monotonic
values across machines); `duration_ms=(end-start)/1e6`. `outcome=success`
means an HTTP 200 response with `error=false` and, for version checks, a
separately identified executed version. `error` includes non-200 or
application-reported failure. `timeout` is a client-side timeout and remains a
timeout even if the backend later commits. `unknown` is never silently counted
as success. `http_status` is the **gateway** HTTP status; backend HTTP status
uses the explicitly named `backend_http_status` field, and is `unknown` unless
actually observed. `phase` names the workload stage.

Before/after CPU counters (`/proc/stat`), memory (`free -m`), VM allocations
(`virsh dominfo`) and Docker image IDs are in the manifest. These are
snapshots, not continuous process measurements. An infrastructure fault keeps
partial JSONL and sets the manifest to `failed` or `infrastructure_failed`.

## Test 1: normal conditions

One Locust user uploads fresh function IDs via worker0 at ~1/s, then invokes
one uploaded version at each of worker0, worker1, worker2 and nginx at ~2/s
per active destination. The first invocation **per destination** is labeled
`cold_start` and excluded from steady-state p95 and median. Successful-request
p95 uses linear interpolation between adjacent sorted order statistics
(`rank = .95*(n-1)`); the median uses the usual middle order statistic.
Attempt/success/error/timeout counts include every steady-state attempt.
Compute each run/operation/destination separately; no silent pooling.

The CouchDB catalog's existing source performs a GET for `_rev` before PUT;
the etcd catalog uses one transaction with both code and checksum keys.
Existing `JFN_CATALOG_SPAN` lines support CouchDB sequence diagnosis when
collected. A TCP-stream nginx proxy lacks per-HTTP upstream/request-time
instrumentation; attribution and upstream time are unknown. Client-side nginx
duration is measured, not reinterpreted as nginx processing time.
The strong-consistency gateway accepts only `name` and `code` on upload and
`fn`/`data` on invocation. It rejects the CouchDB branch's optional
`request_id`/`version` fields with HTTP 500 TypeMismatch. For etcd, the JSONL
request ID is **client-local only**; it cannot be used to correlate backend
operations. The rejected first pilot is retained, not counted as performance.

## Test 2: executed-version visibility

Each cycle uploads a new, recognizable `version:<token>` function body to the
same function name via worker0. On successful upload completion, two threads
start polls on worker1 and worker2 behind one barrier. **Both use that single
upload completion `end_ns`** as their reference. Every poll is a separate raw
request with start/end, expected and executed versions, error and HTTP status.
First poll delay is separately recorded per worker. A cycle completes when
the first invocation response containing the expected *executed* version
arrives; elapsed time includes client scheduling, network, JFN lookup and
execution. Failed uploads are recorded as censored for both workers; no poll
time is fabricated. A deadline without a matching response is censored.
Stale = successful invocation of a version other than expected. Each
successful cycle's elapsed time is measured to response receipt. Per-worker
p95 is reported only with >=20 completed cycles; report completed/attempted,
stale, poll errors and timeouts separately. Validation checks overlapping
request intervals whenever both polling loops are active. This is **not**
pure CouchDB replication time.

## Test 3: partition and recovery

After a known baseline upload, member2's host INPUT/OUTPUT/FORWARD traffic
to/from members0 and1 is dropped. Member0↔member1, worker2↔member2 and
client↔workers remain reachable. Kollaps control ports are exempted. Before
and after firewall changes, connectivity is explicitly tested by ping.
During the partition exactly **one** majority-side and **one** minority-side
upload are attempted concurrently; invocations from all workers continue at
low frequency. Client timeouts are kept. After healing, ordinary backend reads
of each member's code/version and low-frequency JFN invocations continue for a
bounded window. CouchDB reads ask for `_conflicts`, which is reported only if
actually present. A 409 on a stale `_rev` is not proof of replica reconciliation.

`heal_completed_ns` is the recovery origin. The first successful JFN
invocation is observed directly. The first successful Function Catalog access
is **only inferred/bounded** by this invocation because Runner's source
requires a checksum lookup before execution; it is not an independent sodep
probe. The first invocation executing a version that all three ordinary
backend reads agree on is recorded separately. Censored recovery milestones
remain censored. Recovery polling resolution is `backend_probe_interval_s`
plus request durations; results are not more precise than that. CouchDB
catalog spans and direct store reads are diagnostics, not substitutes for
client success. Existing successful PUT spans report `pcap_pending` rather
than actual HTTP status, so 201/202 remain unknown without a direct HTTP
observation. Source evidence for etcd's transaction and Runner's checksum
lookup is recorded; no internal etcd fault is inferred solely from timeout.

## Limitations and run validity

The VM clocks are not measured for sub-second alignment: cross-host CouchDB
log timestamp comparisons are explicitly tentative. Single-host monotonic
durations do not have this problem. No continuous CPU telemetry, packet
reassembly, synthetic completions, or independent sodep Catalog probe is
included. Validate each run's mandatory event fields, phase coverage, poll
overlap and partition/heal evidence before summaries. Missing observations,
unknown backend statuses, and poor application performance are retained.
Infrastructure faults preserve partial data and block definitive figures.
