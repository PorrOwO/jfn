# JFN source snapshots used by the thesis lab

| Backend | Source directory | Original Git commit | Docker image tag |
| --- | --- | --- | --- |
| CouchDB | `couchdb/` | `bfebf901ab5362b241aa044f379f94688fcd9e8e` (`eventual-consistency`) | `:eventual` |
| etcd | `etcd/` | `651f80641a166f23a7ea12cfc3ff6bfb1cdf281f` (`strong-consistency`) | `:strong` |

Each snapshot contains the Jolie source, Java checksum helper, Docker build
files and source-branch documentation. It does **not** require those branch
names to exist in a checkout of the thesis tag. In both original commits,
`jocker.ol` is a symlink to `jocker-source/InterfaceAPI.iol`. That single
interface file is copied into each source snapshot from the pinned root
submodule so Docker's `COPY *.ol` can resolve the symlink within its build
context; its bytes are not a modified JFN implementation. The complete
`jocker-source` submodule is recorded once at repository root, pinned to
`a655bfb6d67596126131559eb512efb9a6fd1fc4`.

The thesis branch keeps JFN source only in these two named snapshots. Build
through `terraform-deploy/jfn-lab/build-images.sh`; do not edit one backend
between comparable measurements. `SOURCE_COMMITS` supplies the provenance
labels for the built images; the tagged tree is the source of truth for the
bytes built.
