#!/usr/bin/env python3
"""Reproduce the CouchDB Test 3 conflict/winner/Runner report from original JSONL."""
import json
from collections import Counter

from common import ROOT

BASE = ROOT / "results/definitive/couchdb"
PHASES = ("before", "during", "after")
WORKERS = ("worker0", "worker1", "worker2")


def main():
    rows = []
    for network in ("local", "kollaps"):
        for n in range(1, 4):
            run = BASE / network / "test3" / f"run-{n:02}"
            manifest = json.loads((run / "manifest.json").read_text())
            events = [json.loads(line) for line in (run / "events.jsonl").read_text().splitlines()]
            reads = [e for e in events if e["operation"] == "backend_read"]
            final = {e["worker"]: {
                "status": e["http_status"], "outcome": e["outcome"],
                "revision": e.get("revision"), "version": e.get("observed_version"),
                "recorded_conflicts": e.get("conflicts"),
            } for e in reads if e["phase"] == "final"}
            revisions = {e["revision"] for e in final.values() if e["status"] == 200}
            versions = {e["version"] for e in final.values() if e["status"] == 200}
            winner = ({"revision": next(iter(revisions)), "version": next(iter(versions))}
                      if len(final) == 3 and all(e["status"] == 200 for e in final.values())
                      and len(revisions) == len(versions) == 1 else None)
            executions = {}
            for phase in PHASES:
                executions[phase] = {}
                for worker in WORKERS:
                    calls = [e for e in events if e["phase"] == phase
                             and e["worker"] == worker and e["operation"] == "op"]
                    executions[phase][worker] = {
                        "attempts": len(calls),
                        "executed_versions": dict(Counter(e["observed_version"] for e in calls
                                                          if e["outcome"] == "success"
                                                          and e["observed_version"])),
                        "success_without_version": sum(e["outcome"] == "success"
                                                       and not e["observed_version"] for e in calls),
                        "errors": sum(e["outcome"] == "error" for e in calls),
                        "timeouts": sum(e["outcome"] == "timeout" for e in calls),
                    }
            rows.append({
                "network": network, "run": f"run-{n:02}",
                "source": str((run / "events.jsonl").relative_to(ROOT)),
                "submitted_versions": manifest["submitted_versions"],
                "conflict_inspection": {
                    "method": "ordinary CouchDB GET per member with conflicts=true",
                    "read_count": len(reads),
                    "successful_reads": sum(e["outcome"] == "success" for e in reads),
                    "failed_reads": sum(e["outcome"] != "success" for e in reads),
                    "reads_with_nonempty_recorded_conflicts": sum(bool(e.get("conflicts")) for e in reads),
                    "note": "The original recorder used data.get('_conflicts', []): "
                            "an absent field and an explicitly empty list are indistinguishable. "
                            "No transient, physical-shard, or unobserved conflict can be ruled out.",
                },
                "final_ordinary_reads": final,
                "unanimous_final_observed_winner": winner,
                "runner_invocation_responses": executions,
            })

    output = BASE / "test3-conflicts-versions.json"
    output.write_text(json.dumps(rows, indent=2, sort_keys=True) + "\n")
    lines = [
        "# CouchDB Test 3: conflitti, revisione finale e versioni eseguite",
        "",
        "Fonte: `test3-conflicts-versions.json` e i `events.jsonl` originali. "
        "Questo report derivato non modifica gli eventi; non comprende il run diagnostico.",
        "",
        "Le letture sono GET ordinarie verso ciascun membro con `conflicts=true`, non "
        "ispezioni dirette delle repliche fisiche. Il recorder normalizza "
        "`data.get('_conflicts', [])`: un campo assente e una lista vuota non sono "
        "distinguibili nei dati salvati. Nessun conflitto **riportato** non prova "
        "assenza di conflitti transitori o non osservati.",
        "",
        "| Rete/run | GET con conflitti non vuoti / totale (errori) | `_rev` finale riportata dai tre membri | Versione finale osservata | Runner: durante / dopo |",
        "| --- | ---: | --- | --- | --- |",
    ]
    for item in rows:
        inspect = item["conflict_inspection"]
        win = item["unanimous_final_observed_winner"]
        executions = item["runner_invocation_responses"]
        def compact(phase):
            parts = []
            for worker, record in executions[phase].items():
                versions = ", ".join(f"{v}:{count}" for v, count in
                                     sorted(record["executed_versions"].items())) or "nessuna"
                parts.append(f"{worker} {versions} (timeout={record['timeouts']}, errori={record['errors']})")
            return "; ".join(parts)
        lines.append(f"| {item['network']}/{item['run']} | "
                     f"{inspect['reads_with_nonempty_recorded_conflicts']}/{inspect['read_count']} "
                     f"({inspect['failed_reads']}) | "
                     f"{'`' + win['revision'] + '`' if win else 'non unanime/ignota'} | "
                     f"{'`' + win['version'] + '`' if win else 'non unanime/ignota'} | "
                     f"durante: {compact('during')}; dopo: {compact('after')} |")
    lines += ["", "Le versioni nelle colonne Runner derivano da risposte di invocazione "
              "riuscite; timeout ed errori non sono reinterpretati come esecuzioni. "
              "I conteggi della fase prima e i dettagli per membro sono nel JSON.", ""]
    (BASE / "TEST3_CONFLICT_REPORT.md").write_text("\n".join(lines))
    print(output, len(rows), "run originali")


if __name__ == "__main__":
    main()
