# Publishing checklist

What to do once so that people and search engines find CiteProof at its home, `https://citeproof.usask.ca`: the checking server, which also serves the website (guides, accuracy, privacy, the browser edition) beside the checker. The release image carries the website, so updating the server updates both (`deploy/README.md`, *Updating*). The website's page *Hosting the website* (`docs/site/pages/deployment.md`, published as `https://citeproof.usask.ca/deployment.html`) explains the build settings mentioned here. This checklist is kept in the repository, not on the website.

These steps cannot guarantee a place in search results: search engines decide ranking themselves. What these steps do is make the site easy to find, read and link to: clear titles and descriptions, a sitemap, verified ownership, and links from places people already look.

## 1. The server

1. Update the server to the release (`deploy/README.md`, *Updating*) and open `https://citeproof.usask.ca/`. Check that `https://citeproof.usask.ca/robots.txt`, `https://citeproof.usask.ca/sitemap.xml` and `https://citeproof.usask.ca/guides.html` load.
2. The former address, `citeproof.palashroy.me` (GitHub Pages), now only sends visitors on: run the **Pages** workflow by hand (**Actions**, **Pages**, **Run workflow**). It refuses to deploy until the server's sitemap lists the guides. It replaces every former page with one that names its new address as canonical and moves on at once. A redirect rule at the DNS provider (a 301 for every address, keeping the path) is better still; keep the former address working for six to twelve months. The workflow no longer counts visits, submits to IndexNow or runs on a schedule: the repository variable `GOATCOUNTER_CODE` and the secrets `GOATCOUNTER_API_TOKEN` and `INDEXNOW_KEY`, if set, are no longer used and can be deleted. The server's website still carries the IndexNow key file, but nothing submits its addresses to IndexNow; Bing learns them from the sitemap submitted in Bing Webmaster Tools.

## 2. Search engines

1. **Google Search Console.** At <https://search.google.com/search-console>, add a *URL prefix* property for `https://citeproof.usask.ca/` and choose the **HTML tag** method. Copy only the code from the `content="..."` part of the tag into `CITEPROOF_GOOGLE_SITE_VERIFICATION=` in `/etc/citeproof/citeproof.env` on the server, run `sudo sh deploy/docker-run.sh` again, then press **Verify**. The server writes the tag on its home page.
2. **Bing Webmaster Tools.** At <https://www.bing.com/webmasters>, add the site, choose the **HTML meta tag** method, and put the code into `CITEPROOF_BING_SITE_VERIFICATION=` in the same file. Bing can also import a site that is already verified in Google Search Console.
3. **Submit the sitemap.** In both tools, submit `https://citeproof.usask.ca/sitemap.xml`. In Search Console, use **URL inspection** on the home page and request indexing once.
4. **The move.** Search Console's *Change of Address* tool is started from the former site's property. It works only for properties at the domain level (a URL-prefix property for `https://citeproof.palashroy.me/` qualifies; one with a path does not), you must own both properties with the same Google account, and the former property must stay verified during the move. Verify it with a DNS TXT record at the DNS provider (Cloudflare) before turning on the redirect rule: either a *Domain* property for `palashroy.me`, or the URL-prefix property `https://citeproof.palashroy.me/` with the **Domain name provider** method; do the same in Bing. The repository variables `SITE_GOOGLE_VERIFICATION` and `SITE_BING_VERIFICATION` write verification tags on the former home page of GitHub Pages, but they work only while those pages are served: once the redirect rule answers every address with a 301, the tag is never read again and a later re-check fails. The tool then checks for a 301 from the former home page and a few other pages, which the redirect pages of GitHub Pages are not (they move on with a refresh); it works only with the redirect rule at the DNS provider. Bing's *Site Move* tool also expects both sites verified and 301 redirects in place. Without them, the canonical links of the redirect pages and the new sitemap tell search engines the new address; it takes longer.
5. Look at the reports after a few days: pages that are not indexed, and the search phrases that already bring visitors.

## 3. Links and listings

Search engines find and trust pages through links from other sites. Add the site where it belongs:

- **Your portfolio:** link to `https://citeproof.usask.ca/` from your home page with descriptive text, for example "CiteProof, a free reference checker for BibTeX, LaTeX and PDF", rather than "click here".
- **GitHub repository:** in the repository's **About** box (the gear next to it), set the description to "Free reference checker for BibTeX, LaTeX and PDF: verifies citations against Crossref, DataCite, OpenAlex, DBLP and arXiv. Rule-based, no AI, private.", set the website to `https://citeproof.usask.ca`, and add topics such as `bibtex`, `latex`, `citation`, `reference-checker`, `bibliography`, `crossref`, `doi`, `research-tools`, `academic-writing` and `open-science`.
- **Social preview:** under **Settings**, **General**, **Social preview**, upload `docs/site/assets/social-preview.png`, the same picture the website uses for link previews.
- **Python Package Index:** the project page on PyPI shows the links from `[tool.citeproof.distribution]` in `pyproject.toml` (`homepage` and `documentation` point to `https://citeproof.usask.ca`); they change with the next release.
- **Downloads:** the server is one machine. Keep the release page (`https://github.com/Roy101/CiteProof/releases`) linked from the README and the About page, so people can get the desktop app while the server is down.

## 4. Journal of Open Source Software

A paper in the [Journal of Open Source Software](https://joss.theoj.org/) (JOSS) gives CiteProof a citable DOI and a reviewed description that researchers can find and cite. Before submitting:

1. Check the requirements in the JOSS documentation: an OSI-approved licence (MIT), a public repository with an issue tracker, documentation, automated tests, and a clear research use.
2. Write `paper.md` (about 250 to 1000 words: summary, statement of need, comparison with similar tools, acknowledgements) and `paper.bib` in the repository. Check `paper.bib` with CiteProof itself.
3. Make a release and archive it on Zenodo, which gives the version its own DOI.
4. Submit at <https://joss.theoj.org/papers/new>. The review happens in public on GitHub; answer the reviewers there.

## 5. Visit counting

A server build of the website contains no counting script (it refuses a GoatCounter code). It carries live parts instead: the Usage page's "Online use", the footer note and the privacy page's "Counting on this website" sit between `<!--citeproof:NAME-->` markers, around the text that is true when nothing is counted. The server, not the build, decides whether it counts: started with `citeproof serve --usage-dir DIR` (as `deploy/docker-run.sh` does), it keeps daily totals of visits and checks without cookies and without keeping any address, and fills those parts with its own numbers and the matching privacy text; without `--usage-dir` the pages keep the built text (`deploy/README.md`, "Usage counting"). The Usage page also shows the GitHub and PyPI numbers read when the release image was built, with their date. For a static copy of the website on a host of your own, visit counting remains available through GoatCounter (`scripts/build_site.py --goatcounter <code>`; see *Hosting the website*).
