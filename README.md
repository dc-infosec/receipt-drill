# Receipt Drill

A shop confirms a reservation for two units. Its recovered SQLite database passes `integrity_check` and shows all ten units for sale. **Which promise disappeared, and can a repair run twice without double charging stock?**

Receipt Drill turns that question into a repeatable experiment on [Virtax](https://github.com/boxd-sh/virtax). It records the promises outside the guest, captures a live writer at three transaction boundaries, and cold-boots five independent disk copies. A deliberately early acknowledgement is the fault. The discrepancy is expected and belongs to the application.

[Watch the 108-second replay](https://github.com/dc-infosec/receipt-drill/releases/download/v1.0.0/receipt-drill.mp4) · [Measured timeline](example/events.jsonl) · [Evidence](example/report.json) · [How it works](#what-virtax-does)

[![Eight free units expected after R1, ten found in the first cold boot](docs/receipt-poster.png)](https://github.com/dc-infosec/receipt-drill/releases/download/v1.0.0/receipt-drill.mp4)

## Check the included run offline

From the repository root with Python 3.12 or 3.13, no cluster or packages needed.

```sh
python -m drill verify example
```

This checks the live witnesses, parent links, distinct boots, stock arithmetic, journal contents, changes during both replays and agreement between the event stream and final report. Pass a single `report.json` for just the report checks. A nonzero exit means the evidence is incomplete, inconsistent or failed to reproduce the experiment. The verifier checks consistency. Authorship and provenance still require trust in the person running the lab.

| Fresh boot | Frozen parent | SQLite | Free at final probe | Outcome |
| --- | --- | --- | ---: | --- |
| `early-check` | before R1 commit | ok | 10 | R1 missing |
| `early-heal` | same | ok | 8 | 10 → 8 → 8 → 8 across audit, two replays and readback |
| `early-repeat` | same | ok | 10 | independent sibling still missing R1 |
| `settled-check` | after R1 commit | ok | 8 | R1 present |
| `ordered-check` | after R2 commit then receipt | ok | 5 | R1 and R2 present |

## Run a new drill

Use a dedicated lab cluster with working KVM, capacity for six machines over the course of the run, three Points and their disk copies. Only one guest needs to run at once. The caller needs the usual permissions for disks, machines, Points and guest exec. Use an empty trusted OCI image. Keep business data and credentials out of it.

1. Follow the [single-server setup](https://docs.virtax.dev/setup/install/one-server) and check `vx node list`. Configure the [Python client](https://docs.virtax.dev/reference/python-sdk) and CLI locally through the normal Virtax environment. Keep the API private and its key out of shell history, files shared with others, and guest images.
2. Install the pinned SDK on the controller and provide a dedicated Python OCI boot disk. The example below uses Bash, `jq`, `vx` and a registry reachable by the cluster. On x86-64 replace `arm64` with `x86-64`. Only arm64 was exercised here.
3. Use the full disk ID. If you already have a prepared disk, set `BOOT` to its ID and skip the import. Each output directory must be new.

```sh
set -euo pipefail
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
BOOT=$(vx disk from-image docker.io/library/python:3.12-slim-bookworm \
    --architecture arm64 --name receipt-lab-base --json | jq -er .id)
vx disk wait "$BOOT"
python -m drill run --base-disk "$BOOT" --out local-run-01
python -m drill verify local-run-01
```

The disposable guest expects `python3` with SQLite, `sleep`, writable `/var/tmp` and `/run`, and a Linux boot ID. No packages are installed inside an experiment. The command never boots or deletes the supplied base disk. If you created it just for this drill you retain control of its lifecycle.

## What Virtax does

1. **One live writer.** A new `disk.copy` starts via `FromOci`. The guest uses SQLite WAL, full synchronization, explicit transactions and an independently flushed receipt journal. `inside.exec` inspects a small status file at each barrier. The controller persists its observation before requesting a Point.
2. **Three Points.** The controller calls `machine.capture`, waits for `point.ready`, checks the writer identity and locates the single frozen boot disk. It verifies the disk before releasing the writer. No sleep is used to guess where a commit falls.
3. **A time boundary.** The writer spends one more unit on R3 only after the third capture. It finishes with four free. R3 in any recovery branch invalidates the run.
4. **Five cold starts.** For each branch, copy the Point's [frozen disk](https://docs.virtax.dev/concepts/disks) and start a new OCI machine with no network devices. Boot identity comes from Linux. A full [Point](https://docs.virtax.dev/concepts/points) resume would bring back the process and its open transaction. This experiment explicitly tests the disk recovery path.
5. **A controlled intervention.** One copy replays its local journal inside a write transaction. An existing ID with the wrong quantity or bad stock balance stops recovery. Only absent reservations are inserted. The host independently compares the resulting ledger against the promises it saw. Repair is restricted to synthetic data in a disposable branch.

```text
                              ┌─ copy → audit                      R1 missing
live writer ─ Point early ────┼─ copy → audit → replay × 2 → audit R1 restored once
     │                        └─ copy → audit                      R1 missing
     ├─────── Point settled ───── copy → audit                      R1 present
     ├─────── Point ordered ───── copy → audit                      R1 + R2 present
     └─────── R3 then stop                                         R3 in no branch
```

## Measured runs

The [example](example) and [three repeats](repeats) ran on 27 December 2026 on one isolated Debian arm64 KVM lab with kernel `7.3.8+deb13-arm64`, Virtax CLI, host and SDK 0.1.22, and Python 3.13.5 on the controller. Each child had one vCPU and 384 MiB. The Python image was preloaded via a private lab registry. Its upstream arm64 OCI manifest for Python 3.12.16 slim bookworm was `sha256:413bab3bc2e1bc14f71d29c71d145ea22d68feec25963f766508908417faec71`. A floating registry tag can change.

| Observation | Count | Min | Median | Max |
| --- | ---: | ---: | ---: | ---: |
| Trial, before cleanup | 4 | 56.500 s | 57.179 s | 60.053 s |
| Capture request through frozen disk checks | 12 | 0.334 s | 0.383 s | 0.629 s |
| Copy request through first cold audit | 20 | 6.500 s | 6.698 s | 7.057 s |

All four runs reproduced the table above. The video replays the example's actual event log at 4× speed, then walks through its checks. The lab tests guest disk recovery. Physical power loss, RAM resume, other storage backends and arbitrary production databases remain outside these measurements.

## Cleanup and failure handling

A run prints a unique `receipt-drill` label. Cleanup runs in reverse creation order, checks ownership and reports failures. An interrupted client, a lost create response or an unavailable server can leave resources behind. If a run fails, retain its partial `events.jsonl`, inspect that exact label with `vx machine list --label receipt-drill=RUN`, `vx point list --label receipt-drill=RUN` and `vx disk list --label receipt-drill=RUN`. Check ownership before removing anything. SDK readiness waits depend on cluster progress. The controller never sweeps other resources. A completed report appears only after successful cleanup.

## Development and provenance

```sh
python -m pip install -r requirements-test.txt
python -m coverage run --branch --source=drill -m pytest -q
python -m coverage report
python tools/mutations.py
for dir in example repeats/*; do python -m drill verify "$dir"; done
```

[Guest program](drill/guest.py) · [Virtax adapter](drill/backend.py) · [Protocol and verifier](drill/experiment.py) · [CLI](drill/cli.py)

Built for the [Virtax Holiday Hackathon](https://virtax.dev/hackathon/). The synthetic workload, controller, independent checks, tests, reports and replay were created during the event. OpenAI Codex generated the implementation and documentation, operated the isolated lab and produced the replay using the recorded measurements. Test doubles are confined to tests. The released runs used the real Virtax SDK and KVM. All data are synthetic. The code here is MIT licensed. Virtax, its SDK, Python, SQLite and the base image retain their own terms.
