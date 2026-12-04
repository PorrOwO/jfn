# JFN experiments (pilot and definitive workloads)

This suite runs against the lab at
`../terraform-deploy/jfn-lab/`: three JFN workers, three pinned store members,
nginx on the manager. The load client runs on the physical host, **outside**
the Kollaps emulated topology. Do not compare manager/nginx and direct-worker
paths as if they were the same network path.

## Install and run

```sh
cd jfn-experiments
python3 -m venv .venv
.venv/bin/pip install 'locust>=2.30,<3' 'requests>=2.31,<3' 'matplotlib>=3.8,<4'

# Pilot-only sequential run: etcd/local, etcd/Kollaps, CouchDB/local,
# CouchDB/Kollaps. Each config executes tests 1, 2, 3 and then shuts down
# the lab (not destroys its disks). Backend changes recreate the disposable lab.
.venv/bin/python run.py pilot-all
.venv/bin/python summarize.py pilots
```

If a pilot fails, retain its run directory and retry with a new identifier,
for example `.venv/bin/python run.py pilot-all --pilot-id pilot-02`.
The original raw events and deployment log are not overwritten.

Individual tests also work independently against an already-running, correctly
configured three-worker lab (with Kollaps active for `--network kollaps`):

```sh
.venv/bin/python test1_performance.py --backend etcd --network local --run-id pilot-manual --pilot
.venv/bin/python test2_visibility.py --backend etcd --network local --run-id pilot-manual --pilot
.venv/bin/python test3_partition.py --backend etcd --network local --run-id pilot-manual --pilot
.venv/bin/python validate.py results/pilot/etcd/local/test1/pilot-manual
```

`run.py pilot-all` runs a **single Locust user** for Test 1; Test 2 uses two
independent polling threads, Test 3 caps concurrent application calls at three
and in-flight uploads at two (one per side). The test workload and pilot
overrides are in `config.json`. Keep the final configuration identical for the
two backends and two networks. Do not edit `config.json` halfway through a
comparison. `--run-id` must be unique; existing results are never overwritten.

After review, definitive repetitions can be run with
`.venv/bin/python run.py definitive-all --confirm-reviewed-pilots` or
individually with `--run-id run-01`, `run-02`, and `run-03` (omit `--pilot`).
**Do not run the definitive campaign until the pilot checks have passed and
parameters are frozen.** The historical campaign contains an explicitly
documented replacement selection for etcd/Kollaps Test 2; **do not** replace
an anomalous run by renaming or overwriting its original directory.
`report_definitive.py` generates non-figure manifests and descriptive
summaries from local data. `summarize.py definitive` has stricter original-run
directory requirements and refuses a campaign with missing/invalid planned
slots; it must **not** be used to fabricate figures for a selected replacement
set. No thesis figures should be generated without integrity review.

## Safety and evidence

- Tests clean up their own uniquely named functions. A failed cleanup remains
  visible as a raw event and must be investigated before the next test.
- Test 3 installs `JFNEXP` iptables rules **only on member2** and removes them
  in `finally`, including on SIGINT/SIGTERM. It refuses to overwrite an existing
  chain. If a process is killed abruptly, inspect and remove ONLY `JFNEXP`
  manually before restarting. Verify the rules and healing from `events.jsonl`.
- Test 3 keeps timed-out client requests as timeouts. Its lightweight Catalog
  log capture records GET-before-PUT and any observed 409. Successful CouchDB
  PUT's exact HTTP status is **unknown in the original Catalog spans**; the
  script will never invent 201 or 202. `reconcile_couchdb_http.py` can
  independently reconcile archived CouchDB access logs where attribution is
  unique. `capture_test3_http.py` is a **separate, optional diagnostic** for
  *new* runs: its restricted PCAP contains HTTP Basic Auth and must never be
  published unredacted. Neither tool rewrites the original events.
- Test 1's nginx TCP-stream logs do not reliably associate individual Locust
  requests with upstream workers or include HTTP request time. Raw events
  explicitly report `nginx_upstream=unknown` rather than guessing.
- Every run captures resource snapshots, source commits, VM allocations, full
  image IDs, raw request events, and (for Kollaps) a freshly verified RTT CSV.
- `results/` is local and Git-ignored to protect raw data from accidental
  overwrites. Back it up after a campaign. Pilot figures are **not** presented
  as definitive figures.

## Thesis raw-data archive

The repository root's [`rawdata.tar.gz`](../rawdata.tar.gz) contains the raw
events and metadata of **36 validated selected definitive runs**, plus the
campaign manifest, index and non-figure summaries. The existing code-only
`thesis-jfn-v1.0.0` tag does not contain the archive; the archive will appear
on the remote branch only after it is committed and pushed. The two original
etcd/Kollaps Test 2 runs (`run-01`, completed but anomalous; `run-02`,
interrupted/invalid) were **excluded from the archive and analysis because
of deployment errors verified manually by the experimenter**. Planned
`run-03` was not executed. They remain listed in the global index but their
original raw files, deployment logs and diagnostic PCAPs are **not in this
archive**. The replacements are `run-02-retry-01`, `run-additional-01` and
`run-additional-02`. Do not infer success from a client timeout or from a
server-only HTTP status. See `../THESIS_REPRODUCIBILITY.md` for the SHA-256
and exact archive scope.
To recreate the six thesis PNG/SVG comparisons from this selected set, use
`../plot_thesis_figures.py`, **not** `summarize.py definitive`: the latter
requires the missing original run slots and draws a different plot style.
The plotting script does not change `results/` or the archived events and
refuses to overwrite existing figures without `--overwrite`.

Read `METHODOLOGY.md` for exact definitions. Pilot and definitive reports
belong with the separately retained run data, not this code-only tag.
For tagged-code requirements and external lab artifacts, read
`../THESIS_REPRODUCIBILITY.md`.
