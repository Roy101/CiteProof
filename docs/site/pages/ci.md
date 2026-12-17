# Use CiteProof in continuous integration

CiteProof can check a paper's references on every push, show its findings next to the source in GitHub code scanning, and fail the build only when something new goes wrong.

## The command

Run it from the repository root, so that the file paths in the SARIF report are relative to the repository:

```bash
pipx install citeproof
citeproof check paper/refs.bib paper/main.tex --project-root . \
    --format sarif,html --out citeproof-out \
    --fail-on error --fail-on-unchecked
```

- `--format sarif` writes `citeproof-out/report.sarif` (SARIF 2.1.0, validated against the official schema before it is written).
- `--fail-on error` makes the run fail on findings of severity error; use `warning` to be stricter.
- `--fail-on-unchecked` also fails when a reference could not be checked at all, for example because a registry was unreachable. Without it, an outage would make the check pass silently.
- Add `--baseline .citeproof/baseline.json` once you have created a baseline: then only new findings and regressions fail the run (see [Baselines](#baselines)). A `--baseline` file that does not exist is an error (exit code 3), so create it first.

## Exit codes

| Code | Meaning |
| ---: | --- |
| 0 | the check ran, and nothing reached the `--fail-on` level |
| 1 | a finding at or above `--fail-on`, a regression against the baseline, an entry that could not be read, or (with `--fail-on-unchecked`) a reference that could not be checked |
| 2 | wrong command-line usage, or an invalid configuration or rule file (with `file:line:col`) |
| 3 | an input cannot be processed at all |
| 4 | a style engine you required with `--require-engine` is unavailable |
| 5 | a snapshot is damaged, or a strict replay needed an answer the snapshot does not have |
| 6 | the local database failed |
| 70 | an internal error in CiteProof; please report it |

Registries that are down, slow or rate-limited never cause exit code 1 on their own: their references count as "unavailable", and only `--fail-on-unchecked` turns that into a failure.

## GitHub Actions with code scanning

This workflow checks the paper on every push and pull request and uploads the findings to GitHub code scanning, where they appear as alerts and as annotations on pull requests. Pin each action to the full commit hash of the release you reviewed.

{% raw %}
```yaml
name: References

on:
  push:
    branches: [main]
  pull_request:

permissions:
  contents: read

jobs:
  citeproof:
    runs-on: ubuntu-latest
    permissions:
      contents: read
      security-events: write   # upload the SARIF report
      actions: read            # needed by the upload in private repositories
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
      - uses: astral-sh/setup-uv@36300bab3f61b84e19f32b6bd26b7897f3c7e951 # v10.4.2
      - name: Install CiteProof
        run: uv tool install citeproof
      - name: Check the references
        env:
          CITEPROOF_CONTACT_EMAIL: ${{ vars.CITEPROOF_CONTACT_EMAIL }}
        shell: bash
        run: |
          baseline=()
          if [ -f .citeproof/baseline.json ]; then baseline=(--baseline .citeproof/baseline.json); fi
          citeproof check paper/refs.bib paper/main.tex --project-root . \
            --format sarif,html --out citeproof-out \
            --fail-on error --fail-on-unchecked "${baseline[@]}"
      - name: Upload to code scanning
        if: ${{ !cancelled() }}
        uses: github/codeql-action/upload-sarif@536ab0cf61cdc964bbc218ac93b5274e7c297b2c # v4.39.7
        with:
          sarif_file: citeproof-out/report.sarif
          category: citeproof
```
{% endraw %}

The upload step runs even when the check fails, so the alerts are always up to date. The baseline is used once you have committed one (see below). The contact email is optional; store it as a repository variable if you want the registries' faster service.

## Baselines

A paper that already has findings can adopt CiteProof without fixing everything first. Accept the current findings once, commit the baseline file, and from then on only new findings fail the build:

```bash
citeproof baseline create paper/refs.bib paper/main.tex --project-root .   # writes .citeproof/baseline.json
git add .citeproof/baseline.json
```

Run it from the repository root with `--project-root .`, as in the CI command: without it, the baseline is written next to the inputs (`paper/.citeproof/baseline.json`), where the CI command does not look.

`citeproof baseline compare` lists what is new, changed and fixed compared with the baseline, and `citeproof baseline show` summarises it. Re-create the baseline when you have fixed findings, so that they cannot quietly come back.

## Accepting a single finding

When a finding is correct but acceptable, suppress it with a written reason instead of lowering a rule's severity for everything:

```bash
citeproof suppress add CP-META-004 smith2020 --justification "We cite the print year"
citeproof suppress list
```

Suppressions are stored in a file you can commit (`rules.suppressions_file` in `citeproof.toml`), can expire (`--expires 2027-06-30`), and are reported in SARIF as suppressed results, so the decision stays visible. A suppression without a justification is itself a finding (`CP-ENG-001`).

## Reproducible runs

Every run records the registry answers it used in a snapshot. Replaying it gives the same `result_hash` on any system and any edition, without contacting a registry:

```bash
citeproof snapshot list                                  # snapshots of recent runs
citeproof snapshot export <snapshot id> --output refs.cpsnap
citeproof check paper/refs.bib --replay refs.cpsnap --strict
```

`--self-check` replays the run's own snapshot right away and fails if the result differs. Committing a snapshot lets reviewers, co-authors or a later CI run see exactly what you saw.

## Other CI systems

CiteProof is an ordinary command, so it works on any CI system that runs Python 3.12 or newer, or Docker. Use the exit code to pass or fail the job, keep `citeproof-out/report.html` as a build artifact for people to read, and import `report.sarif` into any tool that reads SARIF 2.1.0.
