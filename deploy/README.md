# Running the CiteProof checking server (citeproof.usask.ca)

These files run `citeproof serve` on a Linux virtual machine behind nginx with HTTPS, for
many researchers who check their reference lists in the browser at the same time. They are
written for **citeproof.usask.ca** on Ubuntu 24.04 or Debian 12 (nginx 1.22 or newer). For
another name, replace `citeproof.usask.ca` in `nginx/citeproof.conf` and in the commands below.

| File | Purpose |
| --- | --- |
| `nginx/citeproof.conf` | nginx site: HTTPS, HTTP redirect, per-visitor limits, no access log, plain error pages. |
| `nginx/errors/*.html` | Pages nginx shows itself: restarting (retries by itself), upload too large, too many requests. |
| `docker-run.sh` | Starts, updates or rolls back the container on `127.0.0.1:8000` (choose this or the next one). |
| `systemd/citeproof.service` | The same from a Python virtual environment, with the strongest style sandbox. |
| `citeproof.env.example` | Template of the root-only file with the contact email and API keys. |
| `cron/citeproof-cleanup` | Hourly cleanup of expired workspaces (a backup for the server's own cleanup). |

**One server, the whole public site.** The release image carries the public website as well:
the guides, the accuracy, privacy and FAQ pages, the rule reference, the browser edition,
`robots.txt` and `sitemap.xml`. `docker-run.sh` serves them beside the checker
(`CITEPROOF_SITE_DIR=/opt/citeproof-site`, the environment form of `citeproof serve --site-dir`), at the same addresses they had on the
former GitHub Pages site (`/guides.html`, `/accuracy.html`, `/browser/` and so on). The
checker stays at `/`, and `/about` is the hub. Updating the image updates both; nothing else
is copied to the VM. The website's pages set no cookies and count nothing. The usage numbers
on `/usage.html` are those of the day the image was built (the page shows that date).

**What visitors get.** No sign-in. Each browser gets a private workspace that nobody else can
open. It is deleted about 2 hours after its last visit (within a few minutes), and at once
with **Delete my checks now** at the foot of every page, which also stops the visitor's
waiting or running checks. A deleted session's cookie is never accepted again.

**What the server keeps.** Only those workspaces, in `/srv/citeproof/workspace/.sessions/`,
readable by the CiteProof user only. nginx keeps no access log and logs only start-up
problems. CiteProof logs warnings and its own errors, each as one line with the error type,
the page template and an incident number: never an address, a request, a file name or a
reference. The registries receive a DOI, or a title with author surnames and a year, never
the files.

**Limits for many users at once.** Checks run one at a time, started in turns by visitor (a
long queue of one visitor never holds up another's first check). Each browser may have 3
checks waiting or running, each network address 10, the whole server 30; above that,
visitors are told the server is busy (HTTP 503 with `Retry-After: 120`, or 429 for the
browser's or address's own limit) and asked to try again in a few minutes. One check may run
20 minutes, and all the PDF files of one check together get 90 seconds of reading, so a
hostile PDF holds the queue for a minute and a half at most. An upload may hold 32 MiB, a
pasted list 200,000 characters and 500 references, a workspace 200 MiB and 20 checks; new
checks are refused while the data disk has less than 1 GiB free. A 50-reference check takes
about 3 minutes online at the registries' polite pace (500 references about 15 minutes), so
with 10 people checking at once the last one waits about half an hour; the queue page shows
the place in the queue.

**Limits per network address.** nginx passes the visitor's address to CiteProof as
`X-Real-IP` (it replaces anything a client sent). CiteProof keeps only a keyed hash of it in
memory, never logs or stores it, and uses it for the limit of 10 checks per address. Every
nginx limit and that one apply **per network address**, so a whole lab, workshop or campus
network behind one public address (NAT, eduroam) shares them. The nginx numbers (100
connections at once per address, 60 forms a minute per browser, 12 check starts a minute per
address with a burst of 30, 120 API requests a minute) leave room for about 30 people on one
address; they are listed at the top of `nginx/citeproof.conf`, where you change them (then
`sudo nginx -t && sudo systemctl reload nginx`). For a workshop of more than 10 people on one
network, start the server with `sudo CHECKS_PER_ADDRESS=20 sh deploy/docker-run.sh` (or
change `--checks-per-address` in the systemd unit); 30 is the largest value.

## 1. Before you start

- A VM with 2 processors, 4 GB of memory and 20 GB of disk, Ubuntu 24.04 or Debian 12.
- DNS: an `A` record (and `AAAA` for IPv6) from `citeproof.usask.ca` to the VM. `dig +short
  citeproof.usask.ca` must print its address.
- Firewall: ports 80 and 443 open (also in the campus firewall); port 8000 stays closed.
- **Backups and snapshots.** Ask the VM's hosting team (USask ICT) to exclude
  `/srv/citeproof/workspace` from backups and snapshots, or to tell you how long they keep
  them: deleted workspaces must not survive there. Back up nothing else of the data folder.
- The deploy files of the release on the VM:

```bash
git clone --depth 1 --branch v0.2.1 https://github.com/Roy101/CiteProof.git ~/citeproof
cd ~/citeproof
```

## 2. Certificate

**From the university (recommended).** Put the certificate chain and key on the VM, the key
readable by root only (`chmod 600`), and change `ssl_certificate` and `ssl_certificate_key`
in `nginx/citeproof.conf` to their paths. Note the expiry date: you replace these files
yourself, then run `sudo systemctl reload nginx`.

**Let's Encrypt.** While no site is enabled yet, nginx's default site serves `/var/www/html`:

```bash
sudo apt install nginx certbot
sudo certbot certonly --webroot -w /var/www/html -d citeproof.usask.ca
echo 'systemctl reload nginx' | sudo tee /etc/letsencrypt/renewal-hooks/deploy/reload-nginx
sudo chmod +x /etc/letsencrypt/renewal-hooks/deploy/reload-nginx
```

## 3. nginx

```bash
sudo apt install nginx
sudo cp deploy/nginx/citeproof.conf /etc/nginx/sites-available/citeproof
sudo mkdir -p /var/www/citeproof-errors && sudo cp deploy/nginx/errors/*.html /var/www/citeproof-errors/
sudo ln -s ../sites-available/citeproof /etc/nginx/sites-enabled/citeproof
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t && sudo systemctl reload nginx
```

The site answers only `citeproof.usask.ca`; requests for any other name or the bare address
get no answer.

## 4. Private settings

```bash
sudo install -d -m 700 /etc/citeproof
sudo install -m 600 -o root -g root deploy/citeproof.env.example /etc/citeproof/citeproof.env
sudo nano /etc/citeproof/citeproof.env
```

Fill in `CITEPROOF_CONTACT_EMAIL` and `CITEPROOF_OPENALEX_API_KEY`. A public server needs
both: without a key, OpenAlex allows about four reference lists of searches a day for the
whole server, and fewer fake references are found after that. The values never go into the
repository, the image, a command line or a unit file.

## 5. Install and start

**With Docker** (simplest to update):

```bash
sudo apt install docker.io
sudo sh deploy/docker-run.sh
```

The script makes `/srv/citeproof` (owned by user id 10001, the user inside the image, readable
by nobody else), pulls `ghcr.io/roy101/citeproof:0.2.1`, starts the
container on `127.0.0.1:8000` with 3 GB of memory, 2 processors and rotated logs, writes the
cleanup job and waits until the server answers. It restarts with the machine.
`SESSION_HOURS=6`, `MEMORY=6g` or `CPUS=4` before `sh` change those settings.

**The image must be public.** GitHub makes a newly published container package private, so
the first `docker pull` on the VM fails with `denied` until you change it once: on GitHub,
open your profile > Packages > citeproof > Package settings > Change visibility > Public. Then
check from any machine without logging in: `docker logout ghcr.io; docker pull
ghcr.io/roy101/citeproof:0.2.1`.

The style engines (bibtex, pandoc) then run with resource limits only. For the bubblewrap
sandbox add `SANDBOX=1` (it loosens Docker's own confinement so that bubblewrap can start; see
`docs/docker.md`), or use the systemd unit, which always has it.

**Without Docker**: follow the commands at the top of `systemd/citeproof.service`. The unit
runs as its own system user, can write `/srv/citeproof` only, has a memory limit, and runs the
style engines in the bubblewrap sandbox. Then install the cleanup job:
`sudo cp deploy/cron/citeproof-cleanup /etc/cron.d/citeproof-cleanup`.

## 6. Check it

```bash
curl -s http://127.0.0.1:8000/api/v1/health                    # {"status":"ok",...}
curl -sI https://citeproof.usask.ca/ | head -n 1                 # HTTP/1.1 200 OK
curl -s http://127.0.0.1:8000/api/v1/engines | grep -o '"sandbox_level":"[a-z-]*"' | sort -u
curl -s http://127.0.0.1:8000/api/v1/providers | python3 -c 'import json,sys; [print(p["name"], "key:", p["api_key_present"], "email:", p["contact_email_present"]) for p in json.load(sys.stdin)["items"]]'
```

The sandbox level must print `"sandbox_level":"os-sandbox"` with systemd or `SANDBOX=1`
(`limits-only` otherwise). The last command prints one line per registry: `openalex key:
True` and `email: True` on every line mean the private settings are in effect (the values
themselves are never shown). With
systemd, `limits-only` means bubblewrap could not start: `sudo apt install bubblewrap`, and on
Ubuntu 24.04 allow it user namespaces (`docs/docker.md`, bubblewrap notes). Visitors see only
whether engines are available; versions and the sandbox level are shown on `127.0.0.1` only.

Open https://citeproof.usask.ca/ in a browser, paste the sample list and run a check.

## 7. Updating

One command updates the checker and the website together. Take the release's files (this
folder) and start the image of that release; `docker-run.sh` names the release's image
itself, and its only argument is the host name, never a version:

```bash
cd ~/citeproof
git fetch --depth 1 origin tag v0.2.1
git -c advice.detachedHead=false checkout v0.2.1
sudo sh deploy/docker-run.sh
```

It prints a warning if the image serves no website (an image built without it serves only
the checker). The server process answers the website too, so while the container restarts (a
few seconds, longer if a check is running and has to stop) the website pages, `robots.txt` and
`sitemap.xml` answer with nginx's "restarting" page as well; search engines retry such
answers later. Check the result:

```bash
curl -sI https://citeproof.usask.ca/guides.html | head -n 1     # HTTP/1.1 200 OK
curl -s https://citeproof.usask.ca/robots.txt | tail -n 1        # Sitemap: https://citeproof.usask.ca/sitemap.xml
```

If `deploy/nginx/citeproof.conf` changed in the release (the release notes say so), install
it once, as in step 3:

```bash
sudo cp deploy/nginx/citeproof.conf /etc/nginx/sites-available/citeproof
sudo nginx -t && sudo systemctl reload nginx
```

The change of 0.2.1 only adds file types to `gzip_types` (the website's files are then sent
compressed); it is optional, and the website works without it. If you use a university
certificate and changed `ssl_certificate` and `ssl_certificate_key` in your copy of
`nginx/citeproof.conf`, `git checkout` refuses while that change is there: run
`git stash` first, and after the copy above put your two certificate paths back into
`/etc/nginx/sites-available/citeproof` before `nginx -t`.

Roll back to an earlier release the same way, with its tag: its own `docker-run.sh` names its
own image and passes only the options that release knows.

```bash
cd ~/citeproof
git fetch --depth 1 origin tag v0.2.0
git -c advice.detachedHead=false checkout v0.2.0
sudo sh deploy/docker-run.sh            # roll back to 0.2.0 (it has no website: checker only)
docker restart citeproof                # or just restart the running one
```

Optional, for search engines: put the codes of the Google Search Console and Bing Webmaster
Tools verification tags into `/etc/citeproof/citeproof.env`
(`CITEPROOF_GOOGLE_SITE_VERIFICATION=`, `CITEPROOF_BING_SITE_VERIFICATION=`) and run
`sudo sh deploy/docker-run.sh` again; the server writes them on its home page.

Without Docker: `sudo /opt/citeproof/bin/pip install "citeproof[api]==0.2.1"` then
`sudo systemctl restart citeproof` (roll back with the old version number). The Python
package does not carry the website: without Docker the server answers the checker only.

Update only to a version whose GitHub release is published, not a draft: the page About
CiteProof (`/about`) links to the desktop files and `SHA256SUMS` of the running version, and
those links do not work until the release is published.

A stop takes a few seconds: the server stops the running check and records it as stopped,
drops the waiting ones and exits. Visitors keep their workspaces and open forms (the keys are
in the data folder). While it restarts, nginx shows a page that retries by itself; a visitor
whose check was stopped is told to start it again. Update the system with `sudo apt update &&
sudo apt upgrade` as usual.

## 8. Delete all visitor data at once

```bash
docker stop citeproof                                 # or: sudo systemctl stop citeproof
sudo rm -rf /srv/citeproof/workspace/.sessions
docker start citeproof                                # or: sudo systemctl start citeproof
```

This also ends every session (the key that signs the cookies is in that folder).

## 9. Logs and monitoring

| What | Where |
| --- | --- |
| CiteProof | `docker logs citeproof` (rotated: 3 files of 10 MB) or `journalctl -u citeproof` |
| nginx | `/var/log/nginx/citeproof-error.log` (start-up problems only) |
| Cleanup job | `journalctl -t citeproof-cleanup` (the workspaces it removed, or its error) |

Each CiteProof error line names an incident number; a visitor who reports a problem can be
matched to it only by the time. Watch:

- `https://citeproof.usask.ca/api/v1/health` from a monitor every few minutes: it answers
  `503` with `"degraded"` when the data folder cannot be written or has less than 1 GiB free
  (Docker then also shows the container as unhealthy).
- Free disk: `df -h /srv/citeproof`. Each 500-reference check keeps 15 to 20 MB for 2 hours.
- Memory: `docker stats citeproof` (or `systemctl status citeproof`). Memory is returned after
  each check; the 3 GB limit stops only CiteProof if it is ever reached.

## 10. If something goes wrong

- **Visitors see "CiteProof is restarting" for more than a minute**: `docker ps -a`, then
  `docker logs --tail 50 citeproof`; start it again with `sudo sh deploy/docker-run.sh`.
- **"The server is busy"**: 30 checks are waiting. It clears by itself; if it happens often,
  give the VM more processors and start with `CPUS=4`.
- **"10 checks from your network are already waiting or running"**: many people share one
  network address (a workshop, a lab behind NAT). Start the server again with a larger
  `CHECKS_PER_ADDRESS` (at most 30).
- **nginx "Too many requests" page**: a limit in `nginx/citeproof.conf` was reached from one
  address; raise its number there (see "Limits per network address").
- **"The server's storage is nearly full"**: free space on `/srv/citeproof` or make the disk
  larger; expired workspaces go within the hour.
