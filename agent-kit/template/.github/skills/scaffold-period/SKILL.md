---
name: scaffold-period
description: Create the folder structure (reference, validation, input, output and output/archive, each with a README stub) for a new process or reporting period under Automated Processes, without creating any data files. Use when a new period or process starts.
argument-hint: Period YYYYMM
disable-model-invocation: true
---
# Scaffold a reporting period

> Run this with the **excel-decomposer** agent selected: its tool allowlist and hard rules apply to everything below. If another agent is active, say so and stop. Skills take no inputs, so use the text typed after the command (for example `/scaffold-period 202611`); if something required is missing, ask for it before doing anything.

Create the folders for process `process.name` and the period named after the command, from `flow.project.json`, under `Automated Processes/`:

`reference/`, `validation/`, `input/`, `output/` and `output/archive/`, each with a short README stub (copy from `Automated Processes/_EXAMPLE Process/202601/`). Do not copy or create any data files. Do not touch existing folders. Then list which files I need to place in `reference/` and `input/`, and add a line to `docs/WORKING_LOG.md`.
