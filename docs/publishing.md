# Publishing checklist

What to do once, when the website goes live at its own domain, so that people and search engines can find it. The steps assume the official home, `citeproof.palashroy.me`; for your own copy, use your domain instead. The website's page *Hosting the website* (`docs/site/pages/deployment.md`, published as `https://citeproof.palashroy.me/deployment.html`) explains the build settings mentioned here. This checklist is kept in the repository, not on the website.

These steps cannot guarantee a place in search results: search engines decide ranking themselves. What these steps do is make the site easy to find, read and link to: clear titles and descriptions, a sitemap, verified ownership, and links from places people already look.

## 1. Domain and HTTPS

1. At the DNS provider of `palashroy.me`, add a `CNAME` record: name `citeproof`, value `<user>.github.io.` (your GitHub user name).
2. In the repository, open **Settings**, **Pages**, enter `citeproof.palashroy.me` under **Custom domain** and save. When GitHub has checked the record, tick **Enforce HTTPS**.
3. Optionally, verify the domain for your account (**Settings** of your profile, **Pages**, **Verified domains**), so that no other repository can claim it.
4. Run the **Pages** workflow and open `https://citeproof.palashroy.me/`. Check that `https://citeproof.palashroy.me/robots.txt` and `https://citeproof.palashroy.me/sitemap.xml` load.

## 2. Search engines

1. **Google Search Console.** At <https://search.google.com/search-console>, add a *URL prefix* property for `https://citeproof.palashroy.me/` and choose the **HTML tag** method. Copy only the code from the `content="..."` part of the tag into the repository variable `SITE_GOOGLE_VERIFICATION` (**Settings**, **Secrets and variables**, **Actions**, **Variables**), run the **Pages** workflow, then press **Verify**. (If you verify the whole domain with a DNS TXT record instead, the variable is not needed.)
2. **Bing Webmaster Tools.** At <https://www.bing.com/webmasters>, add the site, choose the **HTML meta tag** method, and put the code into the repository variable `SITE_BING_VERIFICATION`. Bing can also import a site that is already verified in Google Search Console.
3. **Submit the sitemap.** In both tools, submit `https://citeproof.palashroy.me/sitemap.xml`. In Search Console, use **URL inspection** on the home page and request indexing once.
4. Look at the reports after a few days: pages that are not indexed, and the search phrases that already bring visitors.

## 3. Links and listings

Search engines find and trust pages through links from other sites. Add the site where it belongs:

- **Your portfolio:** link to `https://citeproof.palashroy.me/` from your home page with descriptive text, for example "CiteProof, a free reference checker for BibTeX, LaTeX and PDF", rather than "click here".
- **GitHub repository:** in the repository's **About** box (the gear next to it), set the description to "Free reference checker for BibTeX, LaTeX and PDF: verifies citations against Crossref, DataCite, OpenAlex, DBLP and arXiv. Rule-based, no AI, private.", set the website to `https://citeproof.palashroy.me`, and add topics such as `bibtex`, `latex`, `citation`, `reference-checker`, `bibliography`, `crossref`, `doi`, `research-tools`, `academic-writing` and `open-science`.
- **Social preview:** under **Settings**, **General**, **Social preview**, upload `docs/site/assets/social-preview.png`, the same picture the website uses for link previews.
- **Python Package Index:** the project page on PyPI shows the links from `[tool.citeproof.distribution]` in `pyproject.toml`; set `documentation` to `https://citeproof.palashroy.me/` before the next release.

## 4. Journal of Open Source Software

A paper in the [Journal of Open Source Software](https://joss.theoj.org/) (JOSS) gives CiteProof a citable DOI and a reviewed description that researchers can find and cite. Before submitting:

1. Check the requirements in the JOSS documentation: an OSI-approved licence (MIT), a public repository with an issue tracker, documentation, automated tests, and a clear research use.
2. Write `paper.md` (about 250 to 1000 words: summary, statement of need, comparison with similar tools, acknowledgements) and `paper.bib` in the repository. Check `paper.bib` with CiteProof itself.
3. Make a release and archive it on Zenodo, which gives the version its own DOI.
4. Submit at <https://joss.theoj.org/papers/new>. The review happens in public on GitHub; answer the reviewers there.

## 5. Visit counting (optional)

To show how many people use the website and the browser edition, and from which countries, on the Usage page (`https://citeproof.palashroy.me/usage.html`):

1. Create a site at <https://www.goatcounter.com/> and choose its code (`<code>.goatcounter.com`).
2. Set the repository variable `GOATCOUNTER_CODE` to the code.
3. In GoatCounter, create an API token with permission to read statistics, and store it as the repository secret `GOATCOUNTER_API_TOKEN` (**Secrets**, not **Variables**). The build never prints it.
4. Run the **Pages** workflow. The pages and the privacy page then say that visits are counted; without the variable, nothing is counted and they say that instead.

GitHub and PyPI numbers need no setup: the workflow reads them with its own token.
