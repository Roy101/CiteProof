"""The ready-made files for running a checking server behind nginx (``deploy/``): they must
match the server's own limits and options, so that an upload the server accepts is never cut
off by nginx and every command line in them is one the CLI takes."""

from __future__ import annotations

import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

from citeproof.api.app import (
    _MULTIPART_OVERHEAD,
    HOSTED_MAX_UPLOAD,
    MAX_SESSION_HOURS,
    PASTE_BODY_BYTES,
)
from citeproof.pipeline.tenancy import EXPOSED_SESSION_HOURS

ROOT = Path(__file__).resolve().parents[3]
DEPLOY = ROOT / "deploy"
NGINX = DEPLOY / "nginx" / "citeproof.conf"
DOCKER_RUN = DEPLOY / "docker-run.sh"
SYSTEMD = DEPLOY / "systemd" / "citeproof.service"
CRON = DEPLOY / "cron" / "citeproof-cleanup"
ENV_EXAMPLE = DEPLOY / "citeproof.env.example"
ERROR_PAGES = DEPLOY / "nginx" / "errors"
NAME = "citeproof.usask.ca"
_UNITS = {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3}


def _directives(text: str, name: str) -> list[str]:
    """The values of every ``name value;`` directive of an nginx file (comments left out)."""
    clean = "\n".join(line.split("#", 1)[0] for line in text.splitlines())
    return [m.group(1).strip() for m in re.finditer(rf"(?m)^\s*{re.escape(name)}\s+([^;]+);", clean)]


def _size(value: str) -> int:
    match = re.fullmatch(r"(\d+)([kKmMgG]?)", value)
    assert match is not None, value
    return int(match.group(1)) * _UNITS[match.group(2).lower()]


def test_all_files_are_there() -> None:
    for path in (NGINX, DOCKER_RUN, SYSTEMD, CRON, ENV_EXAMPLE, DEPLOY / "README.md"):
        assert path.is_file(), path
    for page in ("restarting", "restarting-form", "too-large", "busy"):
        assert (ERROR_PAGES / f"{page}.html").is_file(), page


def test_nginx_allows_every_upload_the_server_accepts() -> None:
    sizes = _directives(NGINX.read_text(encoding="utf-8"), "client_max_body_size")
    assert len(sizes) == 1
    limit = _size(sizes[0])
    # the hosted server's own upload limit (the server refuses larger ones in plain words)
    assert limit >= HOSTED_MAX_UPLOAD + _MULTIPART_OVERHEAD
    assert limit >= PASTE_BODY_BYTES
    assert limit <= 2 * HOSTED_MAX_UPLOAD


def _server_blocks(text: str) -> list[str]:
    clean = "\n".join(line.split("#", 1)[0] for line in text.splitlines())
    blocks: list[str] = []
    for match in re.finditer(r"(?m)^server \{", clean):
        depth, i = 0, match.start()
        while True:
            if clean[i] == "{":
                depth += 1
            elif clean[i] == "}":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        blocks.append(clean[match.start() : i + 1])
    return blocks


def test_nginx_site() -> None:
    text = NGINX.read_text(encoding="utf-8")
    assert _directives(text, "server_name").count(NAME) == 2
    assert "301 https://citeproof.usask.ca$request_uri" in _directives(text, "return")
    assert set(_directives(text, "proxy_pass")) == {"http://127.0.0.1:8000"}
    assert set(_directives(text, "proxy_read_timeout")) == {"600s"}
    assert set(_directives(text, "proxy_buffering")) == {"off"}
    headers = _directives(text, "proxy_set_header")
    assert "Host $host" in headers and "X-Forwarded-Proto $scheme" in headers
    # the visitor's address is passed on only as X-Real-IP, set by nginx in every proxied
    # location (it replaces whatever a client sent); never X-Forwarded-For
    assert headers.count("X-Real-IP $remote_addr") == len(_directives(text, "proxy_pass"))
    assert not any("X-Forwarded-For" in h for h in headers)


def test_nginx_keeps_no_visitor_data_and_shows_no_version() -> None:
    """No access log in any server block (port 80 too), an error log of start-up problems
    only, and no nginx version in headers or pages."""
    text = NGINX.read_text(encoding="utf-8")
    blocks = _server_blocks(text)
    assert len(blocks) == 4
    for block in blocks:
        assert _directives(block, "access_log") == ["off"], block
        assert _directives(block, "error_log") == ["/var/log/nginx/citeproof-error.log crit"], block
        assert _directives(block, "server_tokens") == ["off"], block
    # never at http level: many systems already set it in nginx.conf, and nginx refuses a
    # second http-level server_tokens ("directive is duplicate")
    outside = "\n".join(line.split("#", 1)[0] for line in text.splitlines())
    for block in blocks:
        outside = outside.replace(block, "")
    assert len(_server_blocks(outside)) == 0
    assert _directives(outside, "server_tokens") == []


def test_nginx_answers_only_the_servers_name() -> None:
    text = NGINX.read_text(encoding="utf-8")
    listens = _directives(text, "listen")
    assert "443 ssl default_server" in listens and "80 default_server" in listens
    assert _directives(text, "ssl_reject_handshake") == ["on"]
    # a matching certificate name with another Host header is closed too
    catch_all = [b for b in _server_blocks(text) if "default_server" in b]
    assert len(catch_all) == 2
    assert all(_directives(b, "return") == ["444"] for b in catch_all)
    # HTTP/1.1 only: over HTTP/2 nginx shows its bare page for a too-large upload
    assert not any("http2" in listen for listen in listens)
    assert not _directives(text, "http2")


def test_nginx_limits_each_visitor() -> None:
    text = NGINX.read_text(encoding="utf-8")
    zones = _directives(text, "limit_req_zone")
    assert any(z.startswith("$citeproof_post_key ") for z in zones)
    # room for a lab, a workshop or a campus network behind one address (NAT)
    assert _directives(text, "limit_conn") == ["citeproof_conn 100"]
    limits = _directives(text, "limit_req")
    assert limits.count("zone=citeproof_post burst=60 nodelay") == 2
    assert limits.count("zone=citeproof_start burst=30 nodelay") == 2
    # forms count per browser (session cookie), starting a check per address
    assert "__Host-citeproof_private=" in text
    start = re.search(r'map "\$request_method \$uri" \$citeproof_start_key \{(.*?)\}', text, re.S)
    assert start is not None
    for path in ("/checks", "/projects/[^/]+/runs", "/api/v1/projects/[^/]+/runs"):
        assert f"~^POST {path}$" in start.group(1), path
    for name in ("client_body_timeout", "client_header_timeout", "keepalive_timeout"):
        assert _directives(text, name), name
    # slow uploads are buffered by nginx, never held open against CiteProof
    assert set(_directives(text, "proxy_request_buffering")) == {"on"}
    pages = _directives(text, "error_page")
    assert "413 /errors/too-large.html" in pages and "502 503 504 $citeproof_restarting" in pages
    assert 'http-equiv="refresh" content="15"' in (ERROR_PAGES / "restarting.html").read_text(
        encoding="utf-8"
    )
    # after a form was sent during a restart, the page goes to the start page (a GET of the
    # form's address would fail) and says the form was not received
    after_form = (ERROR_PAGES / "restarting-form.html").read_text(encoding="utf-8")
    assert 'http-equiv="refresh" content="15;url=/"' in after_form and "was not received" in after_form
    assert "POST    /errors/restarting-form.html;" in text


def _docker_command() -> list[str]:
    text = DOCKER_RUN.read_text(encoding="utf-8")
    start = text.index("docker run -d")
    end = text.index("\n\n", start)
    return shlex.split(text[start:end].replace("\\\n", " "))


def test_docker_run_is_private_and_bound_to_this_computer() -> None:
    args = _docker_command()
    assert args[args.index("-p") + 1] == "127.0.0.1:${port}:8000"
    serve = args[args.index("serve") :]
    for flag in ("--private-sessions", "--secure-cookies"):
        assert flag in serve
    assert serve[serve.index("--session-hours") + 1] == "$hours"
    assert serve[serve.index("--allowed-host") + 1] == "$name"
    assert 'name="${1:-citeproof.usask.ca}"' in DOCKER_RUN.read_text(encoding="utf-8")
    assert serve[serve.index("--workspace") + 1] == "/data/workspace"
    text = DOCKER_RUN.read_text(encoding="utf-8")
    assert f'hours="${{SESSION_HOURS:-{EXPOSED_SESSION_HOURS}}}"' in text
    # the data folder belongs to the image's user
    assert "install -d -m 700 -o 10001 -g 10001" in text
    assert re.search(r"ARG CITEPROOF_UID=10001", (ROOT / "Dockerfile").read_text(encoding="utf-8"))
    for flag in ("--read-only", "--cap-drop", "--security-opt", "--pids-limit", "--cpus", "--memory"):
        assert flag in args
    assert args[args.index("--memory-swap") + 1] == "$memory"
    assert "max-size=10m" in args and "max-file=3" in args
    # a clean stop (the running check is recorded as stopped), never a kill
    assert "docker stop -t 30 citeproof" in text and "docker rm -f" not in text


def test_secrets_come_from_a_root_only_file() -> None:
    script = DOCKER_RUN.read_text(encoding="utf-8")
    unit = SYSTEMD.read_text(encoding="utf-8")
    assert "env_file=/etc/citeproof/citeproof.env" in script and "--env-file $env_file" in script
    # the only setting on the command line is the website folder, which is no secret
    assert set(re.findall(r"-e (CITEPROOF_[A-Z_]+)=", script)) <= {"CITEPROOF_SITE_DIR"}
    assert "EnvironmentFile=-/etc/citeproof/citeproof.env" in unit
    assert not re.search(r"(?m)^#?\s*Environment=CITEPROOF_", unit)
    values = dict(
        line.split("=", 1)
        for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#")
    )
    assert set(values) >= {"CITEPROOF_CONTACT_EMAIL", "CITEPROOF_OPENALEX_API_KEY"}
    assert all(v == "" for v in values.values()), values
    readme = (DEPLOY / "README.md").read_text(encoding="utf-8")
    assert "install -m 600 -o root -g root deploy/citeproof.env.example" in readme


def test_systemd_unit_is_hardened() -> None:
    text = SYSTEMD.read_text(encoding="utf-8")
    settings = dict(
        line.split("=", 1) for line in text.splitlines() if "=" in line and not line.startswith(("#", " "))
    )
    assert settings["NoNewPrivileges"] == "yes"
    assert settings["ProtectSystem"] == "strict"
    assert settings["ReadWritePaths"] == "/srv/citeproof"
    assert settings["User"] == "citeproof"
    assert settings["MemoryMax"] and settings["TasksMax"] and settings["TimeoutStopSec"]
    command = shlex.split(text.split("ExecStart=", 1)[1].split("\nRestart=")[0].replace("\\\n", " "))
    assert command[command.index("--host") + 1] == "127.0.0.1"
    assert command[command.index("--session-hours") + 1] == str(EXPOSED_SESSION_HOURS)
    assert "--private-sessions" in command and "--secure-cookies" in command
    assert command[command.index("--allowed-host") + 1] == NAME


def test_systemd_unit_lets_the_style_sandbox_start() -> None:
    """bubblewrap needs a netlink socket for its loopback device and an unobstructed /proc to
    mount a fresh one; without either it fails and styles run with resource limits only."""
    text = SYSTEMD.read_text(encoding="utf-8")
    settings = dict(
        line.split("=", 1) for line in text.splitlines() if "=" in line and not line.startswith(("#", " "))
    )
    assert "AF_NETLINK" in settings["RestrictAddressFamilies"].split()
    for directive in (
        "ProtectKernelTunables",
        "ProtectKernelLogs",
        "ProtectProc",
        "ProcSubset",
        "RestrictNamespaces",
    ):
        assert directive not in settings, directive
    readme = (DEPLOY / "README.md").read_text(encoding="utf-8")
    assert "/api/v1/engines" in readme and '"sandbox_level":"os-sandbox"' in readme


def test_cleanup_job_uses_the_hours_of_the_server() -> None:
    """The cleanup job gives no age: it takes the lifetime the server recorded in the workspace,
    so a server started with SESSION_HOURS=6 never loses a workspace to a 2-hour job. The Docker
    job runs in a container of its own (it works while the server is stopped) and is written by
    docker-run.sh with its data folder and image."""
    cron = CRON.read_text(encoding="utf-8")
    script = DOCKER_RUN.read_text(encoding="utf-8")
    lines = [
        line.lstrip("# ").strip()
        for line in (cron + "\n" + script).splitlines()
        if "serve-cleanup" in line and line.lstrip("# ").startswith("17 ")
    ]
    assert len(lines) == 3, lines
    for line in lines:
        args = shlex.split(line)
        assert "--older-than-hours" not in args and "--older-than" not in args
        assert "--workspace" in args
        assert "docker exec" not in line
    assert "/etc/cron.d/citeproof-cleanup" in script
    assert "docker run --rm" in script and "-v ${data}:/data ${image}" in script
    # what the job prints (and its errors) goes to the system log, never thrown away
    for line in lines:
        assert line.endswith("2>&1 | logger -t citeproof-cleanup"), line
        assert ">/dev/null" not in line


@pytest.mark.parametrize("path", sorted(p for p in DEPLOY.rglob("*") if p.is_file()), ids=str)
def test_no_secret_or_personal_value_is_shipped(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert "BEGIN" not in text and "PRIVATE KEY" not in text
    emails = set(re.findall(r"[\w.+-]+@[\w-]+\.[\w.]+", text))
    assert emails <= {"you@example.org"}, emails
    assert not re.search(r"(?m)^\s*CITEPROOF_[A-Z_]+=\S", text)


def test_session_hours_fit_the_server_limit() -> None:
    assert 1 <= EXPOSED_SESSION_HOURS <= MAX_SESSION_HOURS


def test_docker_run_serves_the_website_of_the_release_image() -> None:
    """The release image carries the website; docker-run.sh serves it and warns when the image
    has none. Its only argument is the host name, and the image it names by default is this
    release's, so "checkout the tag, run the script" is the whole update."""
    import citeproof

    args = _docker_command()
    serve = args[args.index("serve") :]
    # the folder goes in as the environment variable, never as --site-dir: an older image (rolled
    # back to with CITEPROOF_IMAGE) has no such option and would stop at once, in a loop
    assert "--site-dir" not in serve
    before = args[: args.index("serve")]
    assert "CITEPROOF_SITE_DIR=/opt/citeproof-site" in [
        before[i + 1] for i, a in enumerate(before) if a == "-e"
    ]
    from citeproof.cli.serve import SITE_DIR_ENV

    assert SITE_DIR_ENV == "CITEPROOF_SITE_DIR"
    text = DOCKER_RUN.read_text(encoding="utf-8")
    assert 'curl -fsS -o /dev/null -H "Host: ${name}" "http://127.0.0.1:${port}/robots.txt"' in text
    image = re.search(r'image="\$\{CITEPROOF_IMAGE:-ghcr\.io/roy101/citeproof:([^}]+)\}"', text)
    assert image is not None
    if re.fullmatch(r"\d+(?:\.\d+)*", citeproof.__version__):
        assert image.group(1) == citeproof.__version__
    readme = (DEPLOY / "README.md").read_text(encoding="utf-8")
    assert (
        "sudo sh deploy/docker-run.sh\n" in readme and "git -c advice.detachedHead=false checkout v" in readme
    )
    # never a version as the script's argument
    assert not re.search(r"docker-run\.sh \d", readme + text)
    if re.fullmatch(r"\d+(?:\.\d+)*", citeproof.__version__):
        # a first installation (steps 1 to 6) takes this release's files and image
        install = readme[readme.index("## 1. Before you start") : readme.index("## 7. Updating")]
        pins = re.findall(r"(?:--branch v|citeproof:)(\d+(?:\.\d+)+)", install)
        assert pins and set(pins) == {citeproof.__version__}, pins
    # a rollback runs the older release's own script, never this one with an older image
    updating = readme[readme.index("## 7. Updating") : readme.index("## 8.")]
    assert "CITEPROOF_IMAGE=" not in updating


def test_nginx_compresses_the_website() -> None:
    types = " ".join(_directives(NGINX.read_text(encoding="utf-8"), "gzip_types")).split()
    for media in (
        "text/css",
        "text/javascript",
        "application/wasm",
        "text/markdown",
        "text/plain",
        "application/xml",
    ):
        assert media in types, media


def test_verification_codes_are_optional_settings_of_the_server() -> None:
    from citeproof.cli.serve import BING_VERIFICATION_ENV, GOOGLE_VERIFICATION_ENV

    text = ENV_EXAMPLE.read_text(encoding="utf-8")
    assert f"\n{GOOGLE_VERIFICATION_ENV}=\n" in text and f"\n{BING_VERIFICATION_ENV}=\n" in text


@pytest.mark.parametrize("argument", ["0.2.1", "v0.2.1", "1", "0.3.0rc1"])
def test_docker_run_refuses_a_version_as_the_host_name(argument: str, tmp_path: Path) -> None:
    """A version given as the argument stops the script before Docker or any folder is touched."""
    script = (DEPLOY / "docker-run.sh").read_text(encoding="utf-8")
    guard_end = script.index("esac\n") + len("esac\n")
    head = tmp_path / "head.sh"
    head.write_text(script[:guard_end] + 'echo "reached $name"\n', encoding="utf-8")
    shell = shutil.which("sh")
    assert shell is not None
    done = subprocess.run([shell, str(head), argument], capture_output=True, text=True, check=False)
    assert done.returncode == 2
    assert "looks like a version" in done.stderr
    assert "reached" not in done.stdout


@pytest.mark.parametrize("argument", [None, "citeproof.usask.ca", "checker.example.org"])
def test_docker_run_takes_a_host_name(argument: str | None, tmp_path: Path) -> None:
    script = (DEPLOY / "docker-run.sh").read_text(encoding="utf-8")
    guard_end = script.index("esac\n") + len("esac\n")
    head = tmp_path / "head.sh"
    head.write_text(script[:guard_end] + 'echo "reached $name"\n', encoding="utf-8")
    shell = shutil.which("sh")
    assert shell is not None
    command = [shell, str(head)] + ([] if argument is None else [argument])
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == f"reached {argument or 'citeproof.usask.ca'}"


# ----------------------------------------------------------------------------- usage counting
IP_COUNTRY_CRON = DEPLOY / "cron" / "citeproof-ip-country"


def test_docker_run_counts_into_its_own_folder() -> None:
    """The usage totals live in $DATA_DIR/usage (owned by the image's user, beside the
    workspace, never inside it), the server gets --usage-dir only from an image that has it,
    and COUNT_VISITS=0 turns counting off."""
    text = DOCKER_RUN.read_text(encoding="utf-8")
    assert 'install -d -m 700 -o 10001 -g 10001 "$data" "$data/workspace" "$data/usage"' in text
    assert 'usage="--usage-dir /data/usage"' in text
    assert re.search(r"--workspace /data/workspace \\\n\s+\$proxy \$usage\n", text)
    assert 'grep -q -- "--usage-dir"' in text
    assert 'if [ "$count" != "0" ]; then' in text and 'count="${count:-1}"' in text
    assert "sed -n 's/^COUNT_VISITS=//p' \"$env_file\"" in text
    # the database is fetched once at install, with the hardening of the other one-off containers
    assert 'citeproof data fetch ip-country --dir /data/usage \\\n                || echo "warning:' in text


def test_only_the_bridge_gateway_may_pass_on_an_address() -> None:
    """X-Real-IP is believed from loopback and the Docker bridge gateway only (never from
    another container or host of the network), and no core file is written."""
    text = DOCKER_RUN.read_text(encoding="utf-8")
    assert 'grep -q -- "--trusted-proxy"' in text
    assert "docker network inspect bridge --format '{{range .IPAM.Config}}{{.Gateway}}{{end}}'" in text
    assert 'proxy="--trusted-proxy ${gateway:-172.17.0.1}"' in text
    assert "--ulimit core=0 \\\n" in text
    unit = (DEPLOY / "systemd" / "citeproof.service").read_text(encoding="utf-8")
    assert "\nLimitCORE=0\n" in unit
    assert "--trusted-proxy" not in unit  # nginx on the same machine: loopback


def test_docker_run_writes_the_monthly_database_job() -> None:
    text = DOCKER_RUN.read_text(encoding="utf-8")
    line = next(row for row in text.splitlines() if row.startswith("41 9 3 * * root docker run"))
    for part in (
        "--rm",
        "--read-only",
        "--cap-drop ALL",
        "--security-opt no-new-privileges:true",
        "--log-driver none",
        "-v ${data}:/data ${image}",
        "citeproof data fetch ip-country --dir /data/usage",
        "| logger -t citeproof-ip-country",
    ):
        assert part in line, part
    assert "chmod 644 /etc/cron.d/citeproof-ip-country" in text
    assert "rm -f /etc/cron.d/citeproof-ip-country" in text  # counting off: no job


def test_the_systemd_setup_counts_too() -> None:
    unit = SYSTEMD.read_text(encoding="utf-8")
    assert "--workspace /srv/citeproof/workspace \\\n    --usage-dir /srv/citeproof/usage\n" in unit
    assert _directives_ini(unit, "ReadWritePaths") == ["/srv/citeproof"]  # the usage folder is inside
    assert '"citeproof[api,server]==' in unit
    cron = IP_COUNTRY_CRON.read_text(encoding="utf-8")
    active = [row for row in cron.splitlines() if row.strip() and not row.lstrip().startswith("#")]
    assert active == [
        "41 9 3 * * citeproof /opt/citeproof/bin/citeproof data fetch ip-country --dir /srv/citeproof/usage "
        "2>&1 | logger -t citeproof-ip-country"
    ]


def _directives_ini(text: str, name: str) -> list[str]:
    return [m.group(1).strip() for m in re.finditer(rf"(?m)^{re.escape(name)}=(.*)$", text)]


def test_nginx_still_passes_the_address_and_keeps_no_log() -> None:
    """Counting reads the visitor's address from X-Real-IP, which nginx sets from the
    connection (replacing what a client sent); nginx itself still logs no request."""
    text = NGINX.read_text(encoding="utf-8")
    assert _directives(text, "proxy_set_header").count("X-Real-IP $remote_addr") >= 2
    for block in _server_blocks(text):
        assert _directives(block, "access_log") == ["off"]


def test_counting_is_documented_for_the_operator() -> None:
    readme = (DEPLOY / "README.md").read_text(encoding="utf-8")
    assert "## Usage counting" in readme
    for part in ("citeproof usage show", "citeproof usage check", "citeproof usage reset", "COUNT_VISITS=0"):
        assert part in readme, part
    assert "CC BY 4.0" in readme and "db-ip.com" in readme
    env = ENV_EXAMPLE.read_text(encoding="utf-8")
    assert re.search(r"(?m)^COUNT_VISITS=$", env)
