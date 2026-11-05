# Changelog — `ka-telemetry`

Each entry records a change to what a user of a fresh clone installs, runs, types or reads in ka-telemetry. It names the project the change was made under. The format follows [Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

## [0.3.0] - 2026-11-05

### Added

- **ka-telemetry** — `runs` and `steps` state their coverage, in text and with `--json`: which file the list of background runs was read from, how many files and records they read, how many lines were unreadable, and where they looked for `logs.jsonl` to point at the per-agent report for each session. The how-to's examples show the statement.
- **ka-telemetry** — Every `agents` and `check` report states how many files and records it read, which files it did not read and why, and how many lines were unreadable, including when nothing has been received yet. `--json` always includes `coverage` with `files_read`, `records_read`, `files_not_read` and `unreadable_lines`. The README and how-to examples show the statement.
- **ka-telemetry** — `agents` and `check` state their coverage, in text and with `--json`: how many files they read, which file they did not read and why, and how many records they could not read. A non-object entry under `resourceLogs`, `scopeLogs` or `logRecords`, an `attributes` entry that is not an object or has no `key`, and a `metrics.jsonl` line whose cost path holds a value of the wrong kind are counted as unreadable and left out. `check` names a number or `true` `agent_type` in every session that holds one. The how-to's per-agent paragraph says when a session, the total or a `--compare` side is left out and named.
- **ka-telemetry** — `context` states its coverage, in text and with `--json`: after its first line it says how many records the file held, or that it did not read the file and why, and how many lines it could not read. The `--json` help now reads "print the result as JSON instead of text".

### Changed

- **ka-telemetry** — `agents` and `check` read `logs.jsonl` and `metrics.jsonl` a line at a time, so their memory stays bounded however large the receiver's files grow. What they print is unchanged.
- **ka-telemetry** — The cost-pointer lookup behind `runs` and `steps` reads `logs.jsonl` a line at a time, so its memory stays bounded too, and `tools/measure_stream_cost.py` measures that read.
- **ka-telemetry** — The cost-pointer lookup keeps its memory bound when many row keys share a hash, without dropping or sampling any row.

### Fixed

- **ka-telemetry** — `agents` and `check` finish on a `logs.jsonl` or `metrics.jsonl` record of the wrong shape, or an attribute whose `key` is a list or an object, instead of stopping with a traceback. The record is counted with the lines they could not read.
- **ka-telemetry** — `agents` finishes when it cannot put one session's rows together, because their costs overflow when summed or a `model` is held both as text and as a number, and names the session it left out and why. `check` does the same.
- **ka-telemetry** — `agents` finishes when sessions that each add up overflow only together, in the `Total cost_usd` line or a `--compare` side, and names the figure it could not add up.
- **ka-telemetry** — `agents` and `check` finish on a `model` that is a number, `true`/`false`, a list or an object.
- **ka-telemetry** — `agents` and `check` finish when a value they group by is a list or an object: `session.id`, `agent.name`, `workflow.run_id` or `query_source` on a request, a label under `--prefix`, a `subagent_completed` record's `session.id` or a cost data point's `session.id`. They name the key they could not use.
- **ka-telemetry** — `agents` and `check` finish when one record's `session.id`, or one session's `agent_type`, is a number or `true`/`false` beside text.
- **ka-telemetry** — `runs` and `steps` offer an `agents --where session.id=<id>` cost pointer only where that command shows the session's cost, and keep every pointer it backs. That holds when another session on the stream is left out, when a session's id sits only on the resource, and when one id is named both ways.

### Security

- **ka-telemetry** — `turn-on` opens the staging file it writes Claude Code's settings through as private (`0600`) from its first byte, so the new settings never sit in a file other users can read. The settings file keeps its mode after the replace.
