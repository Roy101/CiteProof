No website in this build of the image.

The release workflow (.github/workflows/docker.yml) builds the public website in its server
layout (scripts/build_site.py --layout server) and gives it to "docker build" as the build
context named "site", which takes the place of this folder. An image built without it serves
the checker only: "citeproof serve --site-dir /opt/citeproof-site" then logs that the folder
holds no website.
