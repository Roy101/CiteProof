# Use CiteProof in continuous integration

CiteProof can check a paper's references on every push, show its findings next to the source in GitHub code scanning, and fail the build only when something new goes wrong.

## GitHub Action

Add this file to your repository as `.github/workflows/references.yml`:

```yaml
name: References
on: [push, pull_request]
permissions:
  contents: read
jobs:
  citeproof:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
      - uses: Roy101/CiteProof@v0.2.4
        with:
          files: paper/refs.bib paper/main.tex
```

The action installs CiteProof 0.2.4 from PyPI into its own virtual environment (with hash-pinned dependencies; your job's Python is not changed), runs `citeproof check`, and fails the step with the exit status of the check (see [Exit codes](#exit-codes)). It works on GitHub-hosted Linux, macOS and Windows runners, and on self-hosted runners that have bash; jobs that run in a `container:` are not supported. Each run leaves:

- a job summary on the run page: the verdict counts, the findings with their locations, and what the exit status means;
- annotations at the lines of the findings, on the run page and in a pull request's changed files (GitHub shows at most ten of each level per step; the summary and the report list all findings);
- a workflow artifact `citeproof-report` with `report.html`, `report.json` and `report.sarif`, and, for a run that contacted the registries, `run.cpsnap`: the snapshot of every registry answer, for an exact replay (see [Reproducible runs](#reproducible-runs)).

A tag of the action installs the CiteProof release of the same number. For the strongest guarantee, pin the action to the full commit hash of the release tag you reviewed, as with any third-party action: `uses: Roy101/CiteProof@<commit hash> # v0.2.4`.

### Inputs

| Input | Default | Meaning |
| --- | --- | --- |
| `files` | (required) | Files or folders to check, relative to the repository root. Separate them with spaces or new lines; quote a path with spaces (`"my paper/refs.bib"`). Glob patterns such as `paper/**/*.bib` are expanded; a pattern that matches nothing is an error. A name that exists as written is that file, even with `[`, `]`, `*` or `?` in it. |
| `fail-on` | `error` | Fail on findings of this severity or higher: `error`, `warning`, `info` or `off`. |
| `fail-on-unchecked` | `true` | Also fail when a reference could not be checked because a registry was unreachable, slow or rate-limited. |
| `baseline` | `.citeproof/baseline.json` | Baseline of accepted findings, relative to `project-root`. The default file is used once you have committed it; `none` turns it off. |
| `config` | | Project configuration file (default: `citeproof.toml` in `project-root`). |
| `project-root` | `.` | Project folder. Keep `.` when you upload SARIF. |
| `formats` | `html` | Report formats besides `json` and `sarif`, which are always written. |
| `out` | `citeproof-out` | Folder for the reports, of its own: the reports of an earlier run in it are removed first, so it cannot be the repository root or `project-root`. |
| `sarif` | `false` | Upload `report.sarif` to GitHub code scanning (see below). Annotations are then left to code scanning. |
| `sarif-category` | `citeproof` | Code scanning category of the upload (letters, digits and `- _ . /`). Each upload replaces the alerts of the last one in the same category: give each job of a matrix, and each use of the action in one job, its own category. |
| `annotations` | `auto` | `auto` (when `sarif` is `false`), `true` or `false`. |
| `summary` | `true` | Write the job summary. |
| `artifact-name` | `citeproof-report` | Name of the report artifact; empty for none. Give each job of a matrix its own name. |
| `contact-email` | | Contact email for the registries' faster service, for example `{% raw %}${{ vars.CITEPROOF_CONTACT_EMAIL }}{% endraw %}`. |
| `replay` | | Answer every lookup from this snapshot instead of the registries. |
| `strict` | `true` | With `replay`: fail (exit status 5) when the snapshot lacks an answer. |
| `as-of` | | Reference date of the run, `YYYY-MM-DD`. |
| `extra-args` | | Further arguments of `citeproof check`, one per line. |
| `version` | `0.2.4` | CiteProof release to install. Another release resolves its dependencies with pip, without hashes. |
| `python-version` | `3.12` | Python used for CiteProof. |

### Outputs

`exit-code` (0 passed, 1 failed, 2 to 70 could not run), `result` (`passed`, `failed` or `error`), `references`, `verified`, `verified-with-corrections`, `needs-attention`, `unchecked`, `errors`, `warnings`, `notes`, `result-hash`, `report-dir`, `sarif-file`, `json-file`, `html-file`, `snapshot-file` and `citeproof-version`. Counts are per publication (duplicate entries count once); with a baseline, the finding counts leave out findings the baseline already accepts. To act on the outputs after a failure, give the step an `id` and `continue-on-error: true`, and read `steps.<id>.outputs.exit-code`.

### Code scanning

With `sarif: true` the findings appear as code scanning alerts and as annotations on pull requests. The upload needs more permissions for the job, and in a private repository GitHub Code Security must be enabled:

{% raw %}
```yaml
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
      - uses: Roy101/CiteProof@v0.2.4
        with:
          files: paper/refs.bib paper/main.tex
          sarif: true
          contact-email: ${{ vars.CITEPROOF_CONTACT_EMAIL }}
```
{% endraw %}

If the upload fails (a missing permission, Code Security not enabled, or a token that cannot write security events, as in runs triggered by Dependabot), the reports are still kept as the artifact, and the last step of the action reports the failed upload and fails the job; the job summary still shows the result of the check.

### When a registry is down

A registry that is unreachable, slow or rate-limited never turns into a wrong verdict: its references count as not checked. With the default `fail-on-unchecked: true` the run then fails, and the summary says how many references could not be checked, so an outage cannot make the check pass silently. Set it to `false` to report them without failing; the `unchecked` output still counts them. A reference that could not be read at all (in a reference list or a PDF) is never looked up, so it is not counted as unchecked: it is a finding of its own, and the summary lists it.

## The command

The action runs this command, which works the same on any CI system. Run it from the repository root, so that the file paths in the SARIF report are relative to the repository:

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

## GitHub Actions without the action

The same check as plain workflow steps, for example to control the installation yourself. Pin each action to the full commit hash of the release you reviewed.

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
```
{% endraw %}

The upload step runs even when the check fails, so the alerts are always up to date. Code scanning files the upload under the category written in the report (`citeproof/check/`), whatever the upload's `category` input says; to check several papers of one repository in separate jobs, use the action, whose `sarif-category` input sets that category. The baseline is used once you have committed one (see below). The contact email is optional; store it as a repository variable if you want the registries' faster service.

## Overleaf projects

Overleaf can keep a project in sync with a GitHub repository, and the action then checks the references of every version you push from Overleaf. GitHub synchronisation is an Overleaf premium feature (Overleaf Commons, group and individual subscriptions); only the project owner can set it up, and only repositories on github.com can be used.

1. In Overleaf's Account Settings, link your Overleaf account to your GitHub account.
2. Connect the project. Either open the project, choose **Integrations** in the left sidebar, then **GitHub**, and give the name of a new repository, which Overleaf creates from the project; or start from an existing repository with **New project** > **GitHub repo** > **Import to Overleaf**. An existing Overleaf project cannot be linked to an existing repository.
3. In the repository on GitHub, add `.github/workflows/references.yml` as in [GitHub Action](#github-action), with `files` naming your `.bib` and `.tex` files by their paths in the repository, for example `files: main.tex references.bib`. Make later changes to this file on GitHub too, not in Overleaf: GitHub accepts a push that changes a workflow file only from an app that has the permission to change workflows.
4. Synchronisation is manual. In Overleaf, open **Integrations** > **GitHub**: **Push Overleaf changes to GitHub** creates a commit on GitHub, and the dialog reports when there are changes on GitHub to pull into Overleaf. First pull the commit that added the workflow.

Each push from Overleaf is a commit on the repository's default branch, so the workflow runs on it. The results are on the repository's **Actions** tab: the run's summary page shows the verdicts and findings, and the `citeproof-report` artifact at the bottom of that page holds the full HTML report.

To bring corrections back into Overleaf, change the `.bib` file on GitHub (or edit it in Overleaf directly), then pull the change in Overleaf's GitHub dialog. Push your Overleaf changes before you edit on GitHub: when the same lines change on both sides, Overleaf cannot merge them and pushes its version to a new branch, named with the date and time, which you merge into the default branch on GitHub. Pulling from GitHub can lose or move Overleaf's tracked changes and comments; Overleaf advises against mixing work on GitHub with tracked changes and comments. Overleaf always synchronises the whole project and repository; it cannot leave files out.

## Baselines

A paper that already has findings can adopt CiteProof without fixing everything first. Accept the current findings once, commit the baseline file, and from then on only new findings fail the build:

```bash
citeproof baseline create paper/refs.bib paper/main.tex --project-root .   # writes .citeproof/baseline.json
git add .citeproof/baseline.json
```

Run it from the repository root with `--project-root .`, as in the CI command: without it, the baseline is written next to the inputs (`paper/.citeproof/baseline.json`), where the CI command does not look. The action uses `.citeproof/baseline.json` as soon as it is committed.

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

`--self-check` replays the run's own snapshot right away and fails if the result differs. Committing a snapshot lets reviewers, co-authors or a later CI run see exactly what you saw. The action keeps the snapshot of each run as `run.cpsnap` in its report artifact; give it to the action as `replay` to repeat that run without contacting any registry.

## Other CI systems

CiteProof is an ordinary command, so it works on any CI system that runs Python 3.12 or newer, or Docker. Use the exit code to pass or fail the job, keep `citeproof-out/report.html` as a build artifact for people to read, and import `report.sarif` into any tool that reads SARIF 2.1.0.
