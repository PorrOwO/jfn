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
`thesis-jfn-v1.0.0` tag identifies the code-only release.

The [raw-data archive](rawdata.tar.gz) holds the **36 validated runs selected
for the thesis analysis**, together with manifests and derived audit summaries.
The original etcd/Kollaps Test 2 `run-01` and `run-02`
are excluded from the archive and the analysis because of deployment errors
verified manually by the experimenter; `run-03` was never executed. Their
original measurements have not been relabeled as successes. See
[the experiment README](jfn-experiments/README.md) for the selection and
archive limitations. New test results are written under the Git-ignored
`jfn-experiments/results/` directory.

## Recreate the six thesis figures

[`plot_thesis_figures.py`](plot_thesis_figures.py) reads `rawdata.tar.gz`
**directly**, applies the run replacements recorded in the campaign manifest,
and creates `test{1,2,3}_{local,kollaps}.{png,svg}`. These are the six
comparisons used in the thesis, regenerated from their original selected
events without overwriting them. With Python 3 and Matplotlib installed:

```sh
python3 -m venv jfn-experiments/.venv
jfn-experiments/.venv/bin/pip install 'matplotlib>=3.8,<4'
jfn-experiments/.venv/bin/python plot_thesis_figures.py \
  --archive rawdata.tar.gz --output ../figure_tesi_jfn_v2_recreated
```

To write into the existing `../figure_tesi_jfn_v2/` directory, pass
`--output ../figure_tesi_jfn_v2 --overwrite` **only after backing up or
reviewing its existing figures**. Otherwise the script refuses to replace
files. Labels and underlying statistics match the thesis figures; rendering
is not guaranteed byte-identical across Matplotlib versions. The existing
`thesis-jfn-v1.0.0` code-only tag predates this script and the archive; use
the updated branch for figure reproduction.
