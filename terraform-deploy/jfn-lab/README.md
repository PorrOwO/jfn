# JFN libvirt lab: CouchDB or etcd

Seven VMs: one Swarm manager, three JFN workers and three dedicated store members.
In the 3+3 layout worker `i` always uses member `i` (IP `.20+i` → `.30+i`);
other worker counts use `i mod member_count`. There is no fallback. The manager
serves port 8000 through nginx. A change of backend
**destroys and recreates the disposable lab**, including its Docker store volumes.
The original `/var/lib/libvirt/images/jfn-golden-final-v1.qcow2` is never modified.

## Prepare the dual-backend golden image

Requires Docker, OpenTofu, libvirt pool `default`, the existing golden volume,
`~/.ssh/jfn_lab{,.pub}`, and the initialized `jocker-source` submodule. The
image builder uses `../../sources/couchdb/` and `../../sources/etcd/` from
the tagged checkout; other Git branches are not needed.

```sh
cd terraform-deploy/jfn-lab
./build-images.sh              # builds all five JFN images from EACH branch
./bake-golden.sh               # creates a writable overlay and loads both sets
```

JFN image tags are `:eventual` (CouchDB, eventual-consistency source) and
`:strong` (etcd, strong-consistency source). The archive also contains Jocker,
Docker CLI, nginx, CouchDB and etcd. `bake-golden.sh` refuses to overwrite an
existing destination volume or builder VM; inspect them if a bake fails.
The VM must be shut down before using its disk as a golden image.
The new golden volume is a qcow2 overlay backed by the original image, so
**keep `jfn-golden-final-v1.qcow2` present** for as long as this lab is in use.

## Deploy and test

```sh
./scale.sh --backend couchdb 3
./smoke-test.py couchdb
./scale.sh --backend couchdb --kollaps 3
./smoke-test.py couchdb

./scale.sh --backend etcd 3        # replaces the CouchDB lab
./smoke-test.py etcd
./scale.sh --backend etcd --kollaps 3
./smoke-test.py etcd
```

`./scale.sh 3` defaults to CouchDB; `SKIP_DEPLOY=1` retains infrastructure-only
behavior. With Kollaps enabled the layout is fixed at three workers and three
members. `--kollaps` invokes the tracked bare-metal scripts in
`kollaps/`; install the Kollaps checkout at
`/tmp/opencode/Kollaps` or set `KOLLAPS_SRC`. It checks qdiscs and measures RTTs,
writing results to `/tmp/opencode/jfn-{backend}-regional-verification.csv`.
The topology places manager, worker0, member0 in Europe; worker1/member1 in
North America; and worker2/member2 in Asia-Pacific. Target RTTs are 4 ms
within a region and 74/244/164 ms between EU–NA/EU–AP/NA–AP. Jitter/loss
are disabled. Etcd heartbeat/election defaults are 300/3000 ms for WAN use.

Running `./scale.sh` without `--kollaps` stops this lab's active Kollaps
dashboard and waits for its agents to exit. You can also stop it manually:

```sh
curl -fsS http://127.0.0.1:8088/stop
docker stop kollaps-regional-dashboard
```

The smoke test uploads a uniquely named function to worker0, invokes it via
all three workers and the manager proxy, removes it on worker2 and checks
removal on all four endpoints. Direct worker calls verify shared catalog state.
The store stack, Compose config, and cluster environment are generated
by `tofu apply` under `swarm/generated/`. Run `tofu destroy` to remove the lab.
