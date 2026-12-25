# Privacy and data flow

CiteProof works on your computer. Your manuscript, your bibliography files and the reports stay where they are. To check a reference, CiteProof asks public scholarly registries about it, and it sends them only the minimum needed to look it up.

## What can leave your computer

About your references, exactly one kind of message can leave: a registry query. It holds one of:

- **an identifier lookup:** one persistent identifier that is already in your reference, such as a DOI, arXiv id, PubMed id or ISBN. You can restrict the identifier types that may be sent (`privacy.allowed_identifier_types`);
- **a search:** a title (at most 512 characters), at most 10 author surnames, and a year. A title read from a PDF is sent only when CiteProof is confident it is a title and not running text. Searches can be switched off (`privacy.allow_search = false`).

Nothing else can be expressed: raw reference strings, venues, abstracts, your manuscript text and file names cannot be put into a query. The rule is checked twice, once when the lookups are planned and again by the network layer just before anything is sent; a query that breaks it is refused and that reference is reported as unavailable.

Every request names the program in its User-Agent header as `CiteProof/<version>` with the address of this website; it never holds personal data. The network layer adds two more things, and only when you configured them: your contact email, for the registries that offer a faster service to identified users (PubMed also receives the program name with it, as NCBI asks), and your API key for a registry that has one. They are never written to reports, logs, the cache or the evidence store.

## Which registry receives what

Generated from the providers' own declarations in CiteProof{% if version %} {{ version }}{% endif %}.

<div class="table-wrap">
<table class="providers">
<thead>
<tr>
<th scope="col">Registry</th>
<th scope="col">Host</th>
<th scope="col">Identifier lookups</th>
<th scope="col">Search sends</th>
<th scope="col">API key</th>
<th scope="col">Data licence</th>
</tr>
</thead>
<tbody>
{% for p in providers %}
<tr>
<th scope="row">{{ p.title }}<br><span class="muted small">{{ p.role }}</span></th>
{% if p.hosts %}
<td class="mono" data-label="Host">{{ p.hosts | join(", ") }}</td>
<td data-label="Identifier lookups">{{ p.identifiers or "none" }}</td>
{% else %}
<td data-label="Host"><span class="muted">none</span></td>
<td data-label="Identifier lookups">none sent; {{ p.identifiers }} looked up on your computer</td>
{% endif %}
<td data-label="Search sends">{{ p.search or "no search" }}</td>
<td data-label="API key">{{ p.key }}</td>
<td data-label="Data licence"><a href="{{ p.terms_url }}">{{ p.licence }}</a></td>
</tr>
{% endfor %}
</tbody>
</table>
</div>

A contact email, when you set one, is sent to Crossref, DataCite, PubMed and Europe PMC. API keys are optional for Crossref (Metadata Plus), OpenAlex, PubMed and Semantic Scholar, and are sent only to the registry they belong to.

Retraction Watch is a dataset, not a service: nothing about your references is sent. The dataset is downloaded only when you run `citeproof data fetch retraction-watch`, and it is then searched on your computer. Retraction notices also arrive through Crossref's records. In the same way, `citeproof data fetch ltwa` downloads the ISSN List of Title Word Abbreviations from issn.org when you run it; that download sends nothing about your references either.

## When nothing is sent

- `--offline` (or `network.mode = "offline"`): answers come from the local cache only.
- `--replay SNAPSHOT`: answers come from a recorded snapshot only.
- Each registry can be switched off (`[providers.<name>] enabled = false`).

## The browser edition

The browser edition runs the same program inside your browser. Your files are opened by the page itself and are never uploaded: {% if server %}the server that sends you the page never receives them{% else %}there is no CiteProof server{% endif %}. The registry queries go straight from your browser to the registries, under the same rules as above. The cache and the evidence of your checks are stored in your browser's own storage for this site, and clearing the site data removes them.{% if not server %} A list pasted into the box on the home page goes to the browser edition through the same storage of this browser tab, never through a server; the browser edition takes it into its paste box and removes it from the storage at once.{% endif %}{% if counting %} When an online check finishes, the page also tells this website's visit counter that a check finished, without any detail of it (see [Counting on this website](#counting-on-this-website)).{% endif %}

Browsers do not allow a page to read every registry. In the browser edition, arXiv works are looked up through their DataCite DOIs (10.48550), and retractions are found through the Crossref, PubMed, Europe PMC and OpenAlex records (the Retraction Watch dataset is not installed there). Rendering with TeX and pandoc is shown as unavailable.

## What is stored on your computer

| What | Where |
| --- | --- |
| Reports | `citeproof-out/` next to your paper, or the folder given by `--out` |
| Project state (approvals, suppressions, baselines, run history) | `.citeproof/` next to your paper |
| Cache, evidence and snapshots | your user cache folder (`citeproof config show` prints it) |

Each piece of evidence keeps the query that was sent and the answer that came back, so you can always see exactly what left your computer: the **Evidence** page of the web interface lists it for every reference.

## A server for several people

`citeproof serve` listens on `127.0.0.1`, so only your own computer can reach it. If you start it on another address so that colleagues can use it (`--host 0.0.0.0`), choose who sees what:

| How you start it | Who sees what |
| --- | --- |
| `citeproof serve --host 0.0.0.0 --users serve-users.toml` | Each person signs in with their own access code and sees only their own projects, runs, reports, evidence and snapshots. |
| `citeproof serve --host 0.0.0.0` (or `--private-sessions`) | No sign-in. Each browser gets its own private workspace, kept by a cookie. |
| `citeproof serve --host 0.0.0.0 --token CODE` | One shared workspace: everyone who knows the code sees everything. Use it only for yourself or a group that shares all its work. The server prints a warning. |

**Accounts.** Create the accounts on the server with `citeproof users add NAME --users serve-users.toml`. The command prints a new random access code once; give it to that person. The file keeps only a salted hash of each code, never the code itself, so a lost code cannot be shown again: remove the account with `citeproof users remove NAME` and add it again with the folder id that `remove` printed, `citeproof users add NAME --reuse-folder ID`, so that the person keeps their projects. Without `--reuse-folder`, a new account always starts empty, even under a name that was used before. `citeproof users list` shows the accounts. Add `--admin` for the person who runs the server: administrators also see the folders named with `--project` and the settings page (contact email and API keys, which every check on the server uses). People sign in on the web page with their code; scripts send it to the REST API as `Authorization: Bearer <code>`.

**Private sessions.** Without accounts, each browser gets a private workspace. Nobody else can open it, but clearing the browser's cookies (or using another browser) loses access to it. The server signs each session cookie, so a cookie value made up elsewhere is never accepted. Private sessions keep browsers apart but do not check who anyone is: anyone who reaches the server can start checks (each browser at most 3 at a time, and on a hosted server each network address at most 10), and those checks use the server's contact email and API keys. Use accounts to let only named people in.

**What a hosted server keeps, and for how long.** A person's workspace holds the files they uploaded or pasted, their projects and checks, the reports, and the registry answers saved for those checks. It is kept on the server's disk, readable by the account that runs the server only, and nowhere else.

| Mode | Kept until |
| --- | --- |
| Private session on a server other computers reach | About 2 hours after its last visit (within a few minutes), then the server deletes the whole workspace itself. `--session-hours N` changes the time; the session cookie lasts exactly as long. A check that is still waiting or running is never deleted: the time counts from its end. |
| Private session on `127.0.0.1` (this computer only) | 90 days after its last visit, then deleted the same way. |
| Account (`--users`) | Until the person deletes it, or the server's owner removes it. |

**Delete my checks now.** Everyone can erase their own workspace at once: the link **Delete my checks now** at the foot of every page (and next to **Your checks** on the start page) leads to one confirmation step, and then everything listed above is gone from the server. Checks of theirs that are still waiting are dropped, and a running check is stopped first (within seconds; if it has not stopped yet, nothing is deleted and the page says to try again in a minute). A private session ends with it, and its cookie is never accepted again; an account stays signed in, with an empty workspace. Scripts can do the same with `DELETE /api/v1/workspace`. It never touches the work of anyone else, nor the project folders the server shares. It cannot be undone. The server keeps no backups of workspaces; whoever runs a hosted server must keep its workspace folder out of the machine's backups and snapshots (the `deploy/` runbook asks for this).

**Logs.** The server and the nginx site file of `deploy/` keep no access log: no visitor's address and no request is recorded. On a hosted server behind that nginx site, CiteProof receives the visitor's network address only to limit how many checks one address may have waiting (10 by default, `--checks-per-address`) and, on a server started with `--usage-dir`, for the usage totals described under [Counting on this website](#counting-on-this-website); it keeps a keyed hash of the address in memory (while the check waits or runs, and for the usage totals until midnight UTC), never the address itself, and never writes it to a log or to disk. CiteProof logs warnings and its own errors, each as one line with the type of error, the page template and an incident number, never what a visitor sent. nginx logs start-up problems only.

The server's owner can also delete old private workspaces from a scheduled job: `citeproof serve-cleanup --older-than-hours 2` (or `--older-than 90` for days); `--dry-run` lists them first.

**In both modes**, a project or run of someone else cannot be opened, even with its address: the server answers "not found", exactly as for an address that does not exist. Each person also has their own cache and evidence, so nobody can see which references someone else checked; the private folders on the server's disk are readable by the account that runs the server only. Project folders given with `--project` are visible to administrators only (private sessions have none, so there nobody sees them), or read-only to everyone with `--shared-project`.

Put such a server behind an HTTPS proxy so that the access codes and cookies are encrypted on the network, and add `--secure-cookies` there. The `deploy/` folder of the source code has a ready nginx site file, a `docker run` script, a systemd unit and a cleanup job for that; the [deployment page](deployment.html#a-checking-server-for-your-group) explains them.

## The program sends no usage data

CiteProof does not phone home. The command line, the desktop app, the Docker image, the web interface, the REST API and the browser edition's analysis contain no telemetry, no usage statistics, no crash reporting, no update check, no sign-up and no CiteProof or vendor account. The only accounts are the optional local ones that the person who runs a shared server creates there with `citeproof users add`; they stay on that server. The only messages they send are the registry queries described above and the dataset downloads you start. A public server that its operator starts with `citeproof serve --usage-dir` counts the requests it answers itself, as daily totals on its own disk (see [Counting on this website](#counting-on-this-website)); it sends nothing anywhere either.

## Counting on this website

{% if counting %}
This website counts anonymous visits, so that its owner can see how much it is used. The numbers are public on the [Usage page](usage.html). The counting is done by [GoatCounter](https://www.goatcounter.com/), an open-source counter, through a small script that is part of this website (it is not loaded from another site). It sets no cookie and stores nothing in your browser.

- **A page visit** sends the address of the page (without anything after `?` or `#`) and its title.
- **A finished online check in the browser edition** sends the fixed event name `check-finished` with a fixed title, and nothing about the check: no file name, no reference, no setting, no result and no result hash. Offline checks and replays are not counted, because they promise to contact nothing.
- Each request also carries a random number that only stops the browser from answering a repeated count from its cache; it identifies nothing.
- No referrer is sent. GoatCounter derives the country from the network address of the request and does not store that address. GoatCounter also records the browser and operating system named in the browser's user-agent string; the screen size is not sent.
- Nothing is counted when your browser sends **Do Not Track** or **Global Privacy Control**, when automation software drives the browser, or when the pages are opened from your own computer.

The pages load nothing else from other sites: no fonts, no other scripts, no trackers and no content delivery networks.
{% elif server %}
The pages of this website (the guides, this page, the browser edition and their files) have no counting script and make no counting request. They set no cookies and load nothing from other sites: no fonts, scripts, trackers or content delivery networks.

<!--citeproof:counting-privacy--><p>The server logs no visitor's address and no request, and it counts no visits.</p><!--/citeproof:counting-privacy-->

The checker on the [home page](./) and the [About page](about) of this server are the CiteProof server itself. They set only the cookies they need, both readable by this server alone (`HttpOnly`, sent over HTTPS only) and never by a script:

| Cookie | Set by | What it is for | How long it lasts |
| --- | --- | --- | --- |
| `__Host-citeproof_csrf` | The server's own pages: the checker, the About page and its "page not found" page | Proves that a form you send was made by this server's own page. | Until you close the browser. |
| `__Host-citeproof_private` | The checker's pages only (not the About page, the website's pages or a "page not found" page) | Keeps your private session, so that only this browser can open your checks. | As long as the server keeps your checks after your last visit; the [About page](about#privacy) says how long. |

Opening the checker creates the session's cookie only; the server stores files for it only when you start a check.
{% else %}
This copy of the website counts nothing: it has no counting script, makes no counting request and sets no cookies. Its pages load nothing from other sites: no fonts, scripts, trackers or content delivery networks.
{% endif %}
