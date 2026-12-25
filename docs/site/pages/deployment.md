# Hosting the website

This website and the browser edition are one folder of static files. There is no server-side code, and every link between pages is relative, so the same folder works at `https://<user>.github.io/<repository>/`, at the root of a custom domain, and on any other static web host. {% if server %}Here it is served by the CiteProof server itself, beside the checker on the [home page](./) (see [The website on a CiteProof server](#the-website-on-a-citeproof-server)).{% endif %} When you publish it for the first time, the checklist in `docs/publishing.md` of the source code lists the steps for the domain, search engines and listings.

## Building the site

```bash
uv sync --group docs
uv run python scripts/build_site.py --out build/site
```

These settings change the build. A command-line option wins over the environment variable.

- **Layout:** `--layout static` (the default) builds the website for a static host, with its own home page. `--layout server` builds it for a CiteProof server, which serves it beside its checker (see below). `--layout redirect` builds the pages that send visitors of the former address `citeproof.palashroy.me` to the same page at `citeproof.usask.ca`.
- **Domain:** `--domain citeproof.example.org` or `SITE_DOMAIN`; by default `citeproof.usask.ca`, the home of the official site. A `CNAME` file holding the domain is written at the root of the site, and the domain makes the absolute addresses search engines and link previews need: canonical links, Open Graph tags, `sitemap.xml` and the sitemap line of `robots.txt`. If you host your own copy, set your own domain; `--domain none` (or `SITE_DOMAIN=none`) builds a site without a domain for `https://<user>.github.io/<repository>/`, with no `CNAME`, no sitemap and no absolute addresses. The page for a missing address (`404.html`) is the one exception: GitHub Pages serves it at any depth, so it carries its styles inline and its links start with the site's own address (the domain, or `https://<owner>.github.io/<repository>/` when the repository is set). A build with neither a domain nor a repository gives it relative links, which work only for missing addresses at the top level.
- **Public repository:** `--repository https://github.com/<owner>/<repo>` or `CITEPROOF_REPOSITORY_URL`. It adds the links to the source code, the Releases page and the container image. When absent, the value in `pyproject.toml` is used, and if that is empty too, the pages describe those places in words.
- **Browser edition:** `--browser <folder>` or `SITE_BROWSER_DIR`, the folder of the built browser edition. It is copied into `browser/`, unchanged unless visit counting is on. When absent, the pages say that this build does not include the browser edition.
- **Visit counting (optional):** `--goatcounter <code>` or `GOATCOUNTER_CODE`, the site code of a [GoatCounter](https://www.goatcounter.com/) account (`<code>.goatcounter.com`). Only then does the site count anonymous visits and finished online checks of the browser edition, as described on the [privacy page](privacy.html#counting-on-this-website), and the pages say so. Without it the site contains no counting script and makes no counting request.
- **Search engine verification (optional):** `--google-verification <code>` or `SITE_GOOGLE_VERIFICATION`, and `--bing-verification <code>` or `SITE_BING_VERIFICATION`: the codes of the verification meta tags of Google Search Console and Bing Webmaster Tools, added to the home page.
- **Usage numbers (optional):** `--fetch-usage` (or `SITE_FETCH_USAGE=1`) reads the public numbers for the [Usage page](usage.html) while building: GoatCounter totals with the API token in `GOATCOUNTER_API_TOKEN`, GitHub stars, forks and release downloads (with `GITHUB_TOKEN` if set), and PyPI downloads from pypistats.org. A source that cannot be read is shown as "not available yet". `--usage-file <file>` reads the numbers from a file written earlier with `--save-usage <file>`, so that a build can be repeated exactly.

The build is deterministic: the same sources, settings and usage numbers give the same bytes. It finishes by checking every page: each internal link and anchor must resolve, nothing may be loaded from another site, and no URL may start with `/` (that would break the site below `/<repository>/`). `--check-only` runs the same check on an existing folder.

Besides the pages, every build writes a Markdown copy of each page (`quick-start.html.md` beside `quick-start.html`), `llms.txt` (a short summary with links to those copies), `llms-full.txt` (all of them in one file), `robots.txt`, `humans.txt` and a web manifest. With a domain it adds the IndexNow key file. Built from a git checkout with its full history, the sitemap dates each page by the last commit that changed its sources; a shallow clone gives no dates.

To look at it locally:

```bash
python -m http.server --directory build/site 8000
```

and open <http://127.0.0.1:8000/>.

## The website on a CiteProof server

The official website lives on the CiteProof server at `https://citeproof.usask.ca`, beside the checker. The release image of CiteProof carries it, built with `--layout server` when the image is built, and `citeproof serve --site-dir /opt/citeproof-site` serves it (the `deploy/docker-run.sh` script of the source code does this, through the option's environment variable `CITEPROOF_SITE_DIR`). Updating the server's image updates the website; nothing else is copied to the server.

- **Same addresses.** Every page keeps the address it has on a static host (`/guides.html`, `/accuracy.html`, `/browser/`). The checker is the home page (`/`), and `/index.html` redirects to it. The server's own About page (`/about`) links to the guides, the downloads and the browser edition.
- **No cookies, no sign-in.** The server answers the website's files before anything else: they need no session and set no cookie. Only the checker's own pages set the cookies described on the [privacy page](privacy.html#counting-on-this-website).
- **Content Security Policy as a header.** Every documentation page gets its own strict policy (no script at all), the files of the browser edition get the browser edition's policy (WebAssembly, its worker and the registries), and neither may be shown in a frame of another site.
- **Search engines.** `robots.txt` lets every crawler read the checker and the website and keeps them out of the REST API and of people's checks; `sitemap.xml` lists the home page, the About page, every page of the website and the browser edition. The verification tags of Google Search Console and Bing Webmaster Tools are settings of the server (`CITEPROOF_GOOGLE_SITE_VERIFICATION`, `CITEPROOF_BING_SITE_VERIFICATION`), not of the build.
- **Counting is the server's own.** A server build carries no counting script and refuses the website's visit counting. A server started with `--usage-dir` (environment `CITEPROOF_USAGE_DIR`) keeps daily totals of visits and checks itself, without cookies and without writing any address, and fills in the Online use part of the Usage page, the footer note and the [counting section of the privacy page](privacy.html#counting-on-this-website); without it, those parts say that nothing is counted. The GitHub and PyPI numbers on the Usage page are those of the day the image was built, with that date.

To try it on your own computer:

```bash
uv run python scripts/build_site.py --layout server --out build/site-server
citeproof serve --site-dir build/site-server
```

## GitHub Pages

The repository's `pages.yml` workflow now publishes only the redirect pages of the former address (`--layout redirect`): each former page names its new address as canonical and moves on at once, and any other address moves on to the new home page. It runs by hand only, and refuses to deploy while the new address does not serve the website yet. A redirect rule at the DNS provider (a `301` for every address, keeping the path) does the same job better.

To publish your own copy of the website on GitHub Pages instead, build it with the default static layout and deploy the folder with GitHub's own Pages actions:

1. In the repository, open **Settings**, then **Pages**.
2. Under **Build and deployment**, set **Source** to **GitHub Actions**.
3. Run a workflow that builds the site (`scripts/build_site.py --out <folder>`) and uploads the folder with `actions/upload-pages-artifact` and `actions/deploy-pages`.

The site appears at `https://<user>.github.io/<repository>/`. GitHub Pages serves `.wasm` files with the right type, so nothing else is needed.

## Custom domain

You can serve the site from a subdomain you own, for example `citeproof.example.org`.

1. **DNS.** At your DNS provider, add a `CNAME` record for the subdomain that points to `<user>.github.io` (your GitHub user or organisation name, without the repository):

   | Type | Name | Value |
   | --- | --- | --- |
   | `CNAME` | `citeproof` | `<user>.github.io.` |

   Do not use a wildcard record (`*.example.org`). DNS changes can take up to a day to spread; `dig citeproof.example.org +short` (or `nslookup` on Windows) shows the answer.
2. **Build setting.** Set the repository variable `SITE_DOMAIN` to the domain (**Settings**, **Secrets and variables**, **Actions**, **Variables**). The workflow passes it to the build, which writes a `CNAME` file with the domain at the root of the site. Without the variable the build uses `citeproof.usask.ca`.
3. **GitHub.** In **Settings**, **Pages**, enter the same domain under **Custom domain** and save. GitHub checks the DNS record; when it has, tick **Enforce HTTPS**.
4. Optionally, verify the domain for your account or organisation (**Settings**, **Pages**, **Verified domains**), so nobody else can claim it.

Sites deployed by a GitHub Actions workflow take the custom domain from the repository settings in step 3; the `CNAME` file keeps the domain with the files, which matters if you publish the folder from a branch or move to another host. To serve a copy at the `github.io` address only, set `SITE_DOMAIN` to `none`.

## Other static hosts

Upload the contents of the built folder to any static host (an institutional web server, Netlify, Cloudflare Pages, an S3 bucket and so on). Two things matter:

- **WebAssembly type.** The browser edition loads `.wasm` files, which must be served with the type `application/wasm`; otherwise browsers refuse to start them quickly or at all. JavaScript modules (`.mjs`, `.js`) must be served as `text/javascript`.
- **Same folder.** Keep the folder structure as it is; the site works in any subfolder.

The folder contains an `.htaccess` file that sets these types on Apache servers that allow it. For nginx, add to the `types` block (recent versions already include it):

```nginx
types {
    application/wasm wasm;
    text/javascript  js mjs;
}
```

For other servers, look for "MIME types" in their documentation. To check a deployed site:

```bash
curl -sI https://citeproof.example.org/browser/ | head -n 1
curl -sI https://citeproof.example.org/<path to a .wasm file> | grep -i content-type
```

The second command must print `content-type: application/wasm`.

## Security headers

The documentation pages carry a strict Content Security Policy in the page itself: they load nothing from other sites, and they run no script unless visit counting is on (then only the site's own `assets/count.js`, whose one image request may go to GoatCounter). If your host lets you set response headers, `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer` are good additions. GitHub Pages does not allow custom headers, and none are required.

## A checking server for your group

The website itself is static. To give a group a CiteProof server that checks their uploads (the web interface of `citeproof serve`), run it on a machine of yours behind nginx with HTTPS. The `deploy/` folder of the source code has everything for a Linux virtual machine, and its `README.md` goes through it step by step (DNS, certificate, install, update, logs):

| File | What it is |
| --- | --- |
| `deploy/nginx/citeproof.conf` | The nginx site: HTTPS, redirects HTTP, answers only the server's name, limits each visitor's connections and requests, keeps no access log, shows plain pages while the server restarts. Written for `citeproof.usask.ca`; replace it with your name. |
| `deploy/docker-run.sh` | Starts, updates or rolls back the official container image on `127.0.0.1:8000` with private sessions kept for 2 hours, your host name, Secure cookies, memory and processor limits, rotated logs and its data in a folder. |
| `deploy/systemd/citeproof.service` | The same without Docker, from a Python virtual environment, with the service locked down (no new privileges, a read-only system, one writable folder, a memory limit) and the style sandbox. |
| `deploy/citeproof.env.example` | The root-only file for the contact email and API keys (never on a command line or in the image). |
| `deploy/cron/citeproof-cleanup` | An hourly job that deletes private workspaces whose lifetime has passed (the lifetime the server was started with), in case the server was stopped while they expired; the running server deletes them itself. |

Each visitor gets a private workspace, deleted about 2 hours after its last visit, and can delete it at once with **Delete my checks now**; the [privacy page](privacy.html#a-server-for-several-people) says exactly what is kept. Checks run one at a time, in turns by visitor; the runbook lists the limits (checks per visitor and per server, time per check, upload and workspace size) and how to watch the server. Keep the workspace folder out of the machine's backups and snapshots.

## Publishing a release

Pushing a tag `v<version>` (equal to the package version) runs the `release.yml` workflow. It builds and tests the desktop app for every system and the Python packages (the wheel and the source archive), attaches all of them with a `SHA256SUMS` file to a draft release, and uploads the Python packages to PyPI, so that `pipx install citeproof` and `uv tool install citeproof` install that version.

The PyPI upload uses trusted publishing: no password or API token is stored in the repository. Set it up once, before the first release (and before the documentation goes live, so that nobody else can take the name):

1. Sign in at <https://pypi.org/> and open **Your account**, **Publishing**.
2. Add a pending publisher for the project name `citeproof` with your GitHub owner and repository, the workflow name `release.yml` and the environment name `pypi`. This reserves the name for this repository.
3. In the repository, open **Settings**, **Environments**, create the environment `pypi`, and add yourself under **Required reviewers**. Every upload then waits until you approve it, after you have checked the draft release.

Until the first upload, the install commands that use the name `citeproof` cannot work; the wheel attached to each release can be installed directly (`pipx install ./citeproof-<version>-py3-none-any.whl`).
