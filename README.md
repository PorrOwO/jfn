# JFN — thesis reproduction

This branch packages both JFN implementations without an ambiguous
root-level copy:

- [`sources/couchdb/`](sources/couchdb/) — eventual-consistency implementation;
- [`sources/etcd/`](sources/etcd/) — strong-consistency implementation;
- [`terraform-deploy/jfn-lab/`](terraform-deploy/jfn-lab/) — lab and Kollaps
  deployment;
- [`jfn-experiments/`](jfn-experiments/) — test, validation, and analysis code.

Start with [THESIS_REPRODUCIBILITY.md](THESIS_REPRODUCIBILITY.md) for
requirements, source provenance and commands. The annotated
`thesis-jfn-v1.0.0` tag is local unless explicitly published.

Experimental results and reports are **not** included in this code-only
reference. Running the tests produces data in the ignored
`jfn-experiments/results/` directory; retain and review those results
separately.
