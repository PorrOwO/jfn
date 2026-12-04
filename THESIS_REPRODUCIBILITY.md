# JFN thesis reproducibility reference

Use the **annotated Git tag `thesis-jfn-v1.0.0`** as the immutable code
reference, not the moving `thesis-reproducible` branch. This release carries
the two JFN source snapshots (`sources/couchdb/`, `sources/etcd/`), the lab
deployment scripts (`terraform-deploy/jfn-lab/`) and the independent tests
(`jfn-experiments/`). The source commits are listed in
[`sources/SOURCE_COMMITS`](sources/SOURCE_COMMITS). The lab image builder uses
the named snapshots; no JFN implementation is stored at repository root.

The existing annotated tag contains **code and instructions only**, not the
measurements, Terraform state, VM images, SSH keys, PCAP files or credentials
collected in HTTP captures. The branch can carry the separate
[`rawdata.tar.gz`](rawdata.tar.gz) archive of selected thesis measurements
once that file is committed and pushed; `jfn-experiments/results/` is deliberately Git-ignored.
The annotation on the tag and `git rev-parse thesis-jfn-v1.0.0^{commit}` identify the exact
code version.

## Requirements and external artifacts

Linux host with Docker, OpenTofu (provider versions in
`terraform-deploy/jfn-lab/.terraform.lock.hcl`), libvirt/QEMU and its
`default` storage pool/network, `virt-install`, SSH, Python 3, and enough
resources for seven VMs. The original golden image
`/var/lib/libvirt/images/jfn-golden-final-v1.qcow2` is **external** and not
reconstructible from this Git tag alone. The derived golden image
`jfn-golden-deployment-v2.qcow2` is a writable overlay backed by that
original image; keep the backing file. The SSH identity
`~/.ssh/jfn_lab{,.pub}` must grant the VM's `debian` account access.

For Kollaps, supply a compatible external checkout at
`/tmp/opencode/Kollaps` (or set `KOLLAPS_SRC`); the tracked topology scripts
are in `terraform-deploy/jfn-lab/kollaps/`. Follow the lab
[README](terraform-deploy/jfn-lab/README.md) for host setup and topology.
The images `jolielang/jolie:edge-alpine`, `jolielang/jocker`, nginx and Docker
CLI must be available to Docker; the Jolie `edge-alpine` base tag is not
content-pinned, so a fresh image build is **not promised bit-for-bit
identical** to the original experiment. Record the resulting digests.
`jocker-source` is a pinned Git submodule.

## Build and deploy

From a clone containing the tag (after it has been published):

```sh
git checkout thesis-jfn-v1.0.0
git submodule update --init --recursive
cd terraform-deploy/jfn-lab
tofu init -lockfile=readonly
tofu validate
./build-images.sh                # both snapshots -> /tmp/opencode/jfn-deployment-images.tar
./bake-golden.sh                 # only for a NEW derived image; refuses overwrite
./scale.sh --backend couchdb 3   # LOCAL CouchDB, 3 workers and 3 members
./smoke-test.py couchdb
```

For etcd, use `./scale.sh --backend etcd 3` and
`./smoke-test.py etcd`. A backend change **destroys and recreates** the
disposable lab. Reapplying the *same* backend, or shutting down and starting
its VMs, **does not wipe** its persistent store volumes. Do not treat
same-backend repetitions as fresh databases. `--kollaps` on either
`./scale.sh` command activates the tracked regional topology and verifies
RTTs; also verify the new run's `rtt.csv`. The experiment uses one worker
per member, without fallback. Do not change backend quorum or consistency
settings for comparisons.

## Tests and checks

Use a unique run ID for every execution, and do not mix the pilot and
definitive directories. Install the same Python dependencies on the physical
host, **outside** the Kollaps topology:

```sh
cd ../../jfn-experiments
python3 -m venv .venv
.venv/bin/pip install 'locust>=2.30,<3' 'requests>=2.31,<3' 'matplotlib>=3.8,<4'
# Against an already deployed and healthy CouchDB/local lab:
.venv/bin/python test1_performance.py --backend couchdb --network local --run-id example-01
.venv/bin/python validate.py results/definitive/couchdb/local/test1/example-01
.venv/bin/python test2_visibility.py --backend couchdb --network local --run-id example-02
.venv/bin/python validate.py results/definitive/couchdb/local/test2/example-02
.venv/bin/python test3_partition.py --backend couchdb --network local --run-id example-03
.venv/bin/python validate.py results/definitive/couchdb/local/test3/example-03
```

Use `--backend etcd` for the etcd lab; use `--network kollaps` **only** after
the matching Kollaps deployment. To rehearse with small bounded workloads,
pass `--pilot` to each test (and validate under `results/pilot/...`);
the frozen full workload is in `jfn-experiments/config.json`. Execute **one
test at a time**. The orchestrator `run.py pilot-all` runs all four
configurations sequentially and shuts down each lab; `run.py definitive-all
--confirm-reviewed-pilots` starts a **full 36-run campaign** and must not be
invoked without explicit authorization. For a single configuration, use the
individual commands above. Both the orchestrator and Test 3 alter lab state;
read the [safety notes](jfn-experiments/README.md) first.

Each run saves `manifest.json`, `events.jsonl` and `validation.json` under
`jfn-experiments/results/{pilot,definitive}/<backend>/<network>/<test>/<run-id>/`.
The manifest records commit IDs, runtime image IDs and configuration. Failed
and timed-out requests must not be dropped. Test 1 reports successful-request
latencies and all attempts; Test 2 logs actual executed versions, concurrent
polls and censoring; Test 3 logs partition, healing and interval-bounded
recovery. CouchDB Catalog PUT status in the **original event JSONL** can
remain `unknown`; it must not be inferred from JFN success. A separately
reconciled CouchDB HTTP access log may supply server-side status but never
rewrites the original observation. The PCAP diagnostic tool captures HTTP
Basic Auth and must be kept private. The original experiment's failed
CouchDB `remove` calls occur **only after** the measured workload; retain
them as cleanup errors. See
[`jfn-experiments/METHODOLOGY.md`](jfn-experiments/METHODOLOGY.md).

## Selected raw data

`rawdata.tar.gz` contains 36 validated runs, three for every backend/network/
test combination (etcd or CouchDB, local or Kollaps, tests 1–3). It includes
the original per-run `events.jsonl`, `manifest.json` and `validation.json`,
plus applicable Catalog spans and RTT verification, the campaign selection
manifest, raw-data index and descriptive summaries. The paths in the archive
begin with `jfn-experiments/results/definitive/`. Verify before use:

```sh
sha256sum rawdata.tar.gz
# Expected: 9912b06499fb8d474520d7b633a19bdb61d4f9f5ff9946ced7f5fb2f4e3e8837
tar -tzf rawdata.tar.gz | head
```

In etcd/Kollaps Test 2, the selected runs are `run-02-retry-01`,
`run-additional-01` and `run-additional-02`. The original `run-01`
(completed but anomalous) and `run-02` (interrupted and invalid) were
**excluded from this archive and the analysis because of deployment errors
verified manually by the experimenter**; `run-03` was not executed. The
original event records have not been rewritten. The archive's global index
still references excluded original files, but **those files and the
deployment logs are not included**. This archive is not a complete backup of
every executed or diagnostic run, and it does not contain PCAP captures.
Client timeouts remain timeouts; server-side CouchDB status must not be
presented as a client-visible response.

The six PNG/SVG figures used in the thesis can be regenerated with
[`plot_thesis_figures.py`](plot_thesis_figures.py). From the repository root,
after installing Matplotlib into the ignored `jfn-experiments/.venv`:

```sh
jfn-experiments/.venv/bin/python plot_thesis_figures.py \
  --archive rawdata.tar.gz --output ../figure_tesi_jfn_v2_recreated
```

The script recalculates metrics from the selected validated JSONL: Test 1 is
the median of per-run p95 **successful** request latencies, Test 2 the median
of per-run median completed visibility, and Test 3 counts client-visible
invocation successes and timeouts *during* partition. For etcd/Kollaps
Test 1, worker 1 has a p95 available in only one of three runs; the figure
explicitly notes this. A different Matplotlib version can change pixels
and SVG metadata, not the underlying reported values.

Do not invoke `summarize.py definitive` to make thesis figures until the
**selected** run set has passed integrity review. `report_definitive.py`
generates non-figure summaries from locally available data; the historical
etcd/Kollaps Test 2 substitution is recorded explicitly in its analysis
mapping, not by overwriting events. `report_test3_conflicts.py` separately
reports CouchDB `_conflicts`, the observed winning `_rev` and Runner
versions from the original Test 3 JSONL. These reports require the raw
results: they will not produce the original numbers on a code-only checkout
of the tag without the separate archive.

To shut down an ordinary deployment, stop Kollaps **before** the VMs using
the lab scripts; `tofu destroy` removes the disposable lab. Never run these
commands against an unrelated libvirt deployment.
