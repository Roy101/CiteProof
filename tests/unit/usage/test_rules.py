"""What counts as a page view: the pure rules of :func:`counted_page`, the user-agent list,
the trusted address and the visitor key."""

from __future__ import annotations

import ipaddress

import pytest

from citeproof.api.usage_middleware import trusted_ip
from citeproof.pipeline.usage import (
    AUTOMATED_UA,
    counted_page,
    counted_pages,
    objects_to_counting,
    visitor_key,
)

#: Real user agents of current browsers: each one counts.
BROWSERS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.2903.86",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:133.0) Gecko/20100101 Firefox/133.0",
    "Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0",
    "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.2 Safari/605.1.15",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_2 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.2 Mobile/15E148 Safari/604.1",
    "Mozilla/5.0 (iPad; CPU OS 18_2 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.2 Mobile/15E148 Safari/604.1",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_2 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/131.0.6778.103 Mobile/15E148 Safari/604.1",
    "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36",
    "Mozilla/5.0 (Linux; Android 14; SAMSUNG SM-S918B) AppleWebKit/537.36 (KHTML, like Gecko) SamsungBrowser/27.0 Chrome/125.0.0.0 Mobile Safari/537.36",
    "Mozilla/5.0 (Android 14; Mobile; rv:133.0) Gecko/133.0 Firefox/133.0",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 OPR/116.0.0.0",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36 Vivaldi/7.0.3495.18",
    "Mozilla/5.0 (X11; CrOS x86_64 14541.0.0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Brave/131",
)

#: Crawlers, link previews, monitors, headless browsers, AI crawlers and HTTP libraries: none counts.
AUTOMATED = (
    "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
    "Mozilla/5.0 (Linux; Android 6.0.1; Nexus 5X Build/MMB29P) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.6778.69 Mobile Safari/537.36 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
    "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; Googlebot/2.1; +http://www.google.com/bot.html) Chrome/131.0.6778.69 Safari/537.36",
    "Mozilla/5.0 (compatible; Google-InspectionTool/1.0;)",
    "Mozilla/5.0 (compatible; GoogleOther)",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko; compatible; Google-Read-Aloud; +https://support.google.com/webmasters/answer/1061943) Chrome/131.0.0.0 Safari/537.36",
    "FeedFetcher-Google; (+http://www.google.com/feedfetcher.html)",
    "Mediapartners-Google",
    "APIs-Google (+https://developers.google.com/webmasters/APIs-Google.html)",
    "Mozilla/5.0 (compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm)",
    "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) BingPreview/1.0b",
    "Mozilla/5.0 (compatible; YandexBot/3.0; +http://yandex.com/bots)",
    "Mozilla/5.0 (compatible; Baiduspider/2.0; +http://www.baidu.com/search/spider.html)",
    "Mozilla/5.0 (compatible; DuckDuckBot-Https/1.1; https://duckduckgo.com/duckduckbot)",
    "Mozilla/5.0 (compatible; Yahoo! Slurp; http://help.yahoo.com/help/us/ysearch/slurp)",
    "Mozilla/5.0 (Linux; Android 7.0;) AppleWebKit/537.36 (KHTML, like Gecko) Mobile Safari/537.36 (compatible; PetalBot;+https://webmaster.petalsearch.com/site/petalbot)",
    "Mozilla/5.0 (Linux; Android 5.0) AppleWebKit/537.36 (KHTML, like Gecko) Mobile Safari/537.36 (compatible; Bytespider)",
    "Mozilla/5.0 (compatible; AhrefsBot/7.0; +http://ahrefs.com/robot/)",
    "Mozilla/5.0 (compatible; SemrushBot/7~bl; +http://www.semrush.com/bot.html)",
    "Mozilla/5.0 (compatible; MJ12bot/v1.4.8; http://mj12bot.com/)",
    "Mozilla/5.0 (compatible; DotBot/1.2; +https://opensiteexplorer.org/dotbot)",
    "Mozilla/5.0 (compatible; SeznamBot/4.0; +https://o-seznam.cz/napoveda/vyhledavani/en/seznambot-crawler/)",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_5) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/13.1.1 Safari/605.1.15 (Applebot/0.1; +http://www.apple.com/go/applebot)",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 8_3 like Mac OS X) AppleWebKit/600.1.4 (KHTML, like Gecko) Version/8.0 Mobile/12F70 Safari/600.1.4 (compatible; Amazonbot/0.1; +https://developer.amazon.com/support/amazonbot)",
    "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; GPTBot/1.2; +https://openai.com/gptbot)",
    "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; ChatGPT-User/1.0; +https://openai.com/bot",
    "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; OAI-SearchBot/1.0; +https://openai.com/searchbot",
    "meta-externalagent/1.1 (+https://developers.facebook.com/docs/sharing/webmasters/crawler)",
    "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; PerplexityBot/1.0; +https://perplexity.ai/perplexitybot)",
    "CCBot/2.0 (https://commoncrawl.org/faq/)",
    "cohere-ai",
    "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; MistralAI-User/1.0; +https://docs.mistral.ai/robots",
    "Example-AI",
    "Mozilla/5.0 (Windows NT 6.1; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko; compatible; Diffbot/0.1; +http://www.diffbot.com)",
    "facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)",
    "WhatsApp/2.23.20.0",
    "TelegramBot (like TwitterBot)",
    "Slackbot-LinkExpanding 1.0 (+https://api.slack.com/robots)",
    "Mozilla/5.0 (compatible; Discordbot/2.0; +https://discordapp.com)",
    "Mozilla/5.0 (Windows NT 6.1; WOW64) SkypeUriPreview Preview/0.5",
    "LinkedInBot/1.0 (compatible; Mozilla/5.0; Apache-HttpClient +http://www.linkedin.com)",
    "Twitterbot/1.0",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) HeadlessChrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Linux; Android 11; moto g power (2022)) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36 Chrome-Lighthouse",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 PTST/240201.144 GTmetrix",
    "Mozilla/5.0 (compatible; Pingdom.com_bot_version_1.4_(http://www.pingdom.com/))",
    "Mozilla/5.0 (compatible; UptimeRobot/2.0; http://www.uptimerobot.com/)",
    "Mozilla/5.0+(compatible; UptimeRobot/2.0; http://www.uptimerobot.com/)",
    "Mozilla/5.0 (compatible; StatusCake)",
    "Site24x7",
    "W3C_Validator/1.3 http://validator.w3.org/services",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Electron/33.2.0",
    "Mozilla/5.0 (Unknown; Linux x86_64) AppleWebKit/538.1 (KHTML, like Gecko) PhantomJS/2.1.1 Safari/538.1",
    "python-requests/2.32.3",
    "python-httpx/0.28.1",
    "Python-urllib/3.12",
    "Python/3.12 aiohttp/3.11.10",
    "curl/8.11.1",
    "Wget/1.25.0",
    "Java/17.0.13",
    "okhttp/4.12.0",
    "Go-http-client/2.0",
    "node-fetch/1.0 (+https://github.com/bitinn/node-fetch)",
    "axios/1.7.9",
    "Mozilla/4.5 (compatible; HTTrack 3.0x; Windows 98)",
    "libwww-perl/6.77",
    "Mozilla/5.0 zgrab/0.x",
    "masscan/1.3 (https://github.com/robertdavidgraham/masscan)",
    "Mozilla/5.00 (Nikto/2.5.0) (Evasions:None) (Test:Port Check)",
    "sqlmap/1.8 (https://sqlmap.org)",
    "Mozilla/5.0 (compatible; Nmap Scripting Engine; https://nmap.org/book/nse.html)",
    "CiteProof/0.2.1 (+https://citeproof.usask.ca)",
    "",
)

NAV = {"sec-fetch-dest": "document", "sec-fetch-mode": "navigate"}
PAGES = counted_pages(
    ["/faq.html", "/guides.html", "/404.html", "/browser/index.html", "/browser/", "/robots.txt"]
)


def _counted(**overrides: object) -> bool:
    values: dict[str, object] = {
        "method": "GET",
        "path": "/faq.html",
        "status": 200,
        "content_type": "text/html; charset=utf-8",
        "headers": {**NAV, "user-agent": BROWSERS[0]},
        "pages": PAGES,
    }
    values.update(overrides)
    return counted_page(**values)  # type: ignore[arg-type]


def test_the_tables_are_of_the_reviewed_size() -> None:
    assert len(BROWSERS) >= 20 and len(AUTOMATED) >= 60
    assert len(set(BROWSERS)) == len(BROWSERS) and len(set(AUTOMATED)) == len(AUTOMATED)


@pytest.mark.parametrize("agent", BROWSERS)
def test_real_browsers_count(agent: str) -> None:
    assert AUTOMATED_UA.search(agent) is None
    assert _counted(headers={**NAV, "user-agent": agent})


@pytest.mark.parametrize("agent", AUTOMATED)
def test_automated_clients_never_count(agent: str) -> None:
    assert not _counted(headers={**NAV, "user-agent": agent})


def test_the_counted_pages() -> None:
    assert frozenset({"/", "/about", "/faq.html", "/guides.html"}) == PAGES


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/health",
        "/api/v1/usage",
        "/static/app.css",
        "/assets/site.css",
        "/faq.html.md",
        "/robots.txt",
        "/sitemap.xml",
        "/llms.txt",
        "/browser/",
        "/browser/index.html",
        "/404.html",
        "/index.html",
        "/login",
        "/settings",
        "/projects/abc",
        "/runs/abc/progress",
        "/workspace/delete",
        "/favicon.svg",
        "/browser/pyodide/pyodide.asm.wasm",
    ],
)
def test_other_addresses_never_count(path: str) -> None:
    assert not _counted(path=path)


@pytest.mark.parametrize("method", ["HEAD", "POST", "OPTIONS", "PUT", "DELETE"])
def test_only_get_counts(method: str) -> None:
    assert not _counted(method=method)


@pytest.mark.parametrize(
    ("status", "content_type", "expected"),
    [
        (200, "text/html; charset=utf-8", True),
        (200, "TEXT/HTML", True),
        (304, "", True),
        (200, "application/json", False),
        (200, "text/plain; charset=utf-8", False),
        (301, "text/html", False),
        (302, "text/html", False),
        (303, "text/html", False),
        (404, "text/html; charset=utf-8", False),
        (409, "text/html", False),
        (429, "text/html", False),
        (500, "text/html", False),
        (503, "text/html", False),
    ],
)
def test_only_answered_pages_count(status: int, content_type: str, expected: bool) -> None:
    assert _counted(status=status, content_type=content_type) is expected


@pytest.mark.parametrize(
    "headers",
    [
        {"user-agent": BROWSERS[0]},
        {"user-agent": BROWSERS[0], "sec-fetch-mode": "navigate"},
        {"user-agent": BROWSERS[0], "sec-fetch-dest": "document"},
        {"user-agent": BROWSERS[0], "sec-fetch-dest": "iframe", "sec-fetch-mode": "navigate"},
        {"user-agent": BROWSERS[0], "sec-fetch-dest": "empty", "sec-fetch-mode": "cors"},
        {**NAV, "user-agent": BROWSERS[0], "sec-purpose": "prefetch"},
        {**NAV, "user-agent": BROWSERS[0], "sec-purpose": "prefetch;prerender"},
        {**NAV, "user-agent": BROWSERS[0], "purpose": "prefetch"},
        {**NAV, "user-agent": BROWSERS[0], "sec-gpc": "1"},
        {**NAV, "user-agent": BROWSERS[0], "dnt": "1"},
        {**NAV},
    ],
)
def test_navigation_headers_and_privacy_signals(headers: dict[str, str]) -> None:
    assert not _counted(headers=headers)


def test_privacy_signals() -> None:
    assert objects_to_counting({"sec-gpc": "1"}) and objects_to_counting({"dnt": " 1 "})
    assert not objects_to_counting({"sec-gpc": "0", "dnt": "0"}) and not objects_to_counting({})


@pytest.mark.parametrize(
    ("client", "given", "expected"),
    [
        ("127.0.0.1", "1.2.3.4", "1.2.3.4"),
        ("::1", "2a01:4f8::1", "2a01:4f8::1"),
        ("127.0.0.1", " 1.2.3.4 ", "1.2.3.4"),
        # a private peer is not the proxy unless named with --trusted-proxy: another host of
        # the network or another container on the bridge could claim any address
        ("172.17.0.1", "1.2.3.4", None),
        ("10.0.0.5", "1.2.3.4", None),
        ("192.168.1.9", "1.2.3.4", None),
        ("8.8.8.8", "1.2.3.4", None),  # a public peer cannot claim an address
        ("127.0.0.1", "", None),  # a request straight to the server (the health probe)
        ("", "1.2.3.4", None),
        ("testclient", "1.2.3.4", None),
        ("127.0.0.1", "not-an-address", None),
        ("127.0.0.1", "1.2.3.4, 5.6.7.8", None),
    ],
)
def test_the_address_is_trusted_only_from_the_proxy(client: str, given: str, expected: str | None) -> None:
    found = trusted_ip(client, given)
    assert (str(found) if found is not None else None) == expected


@pytest.mark.parametrize(
    ("client", "proxies", "expected"),
    [
        ("172.17.0.1", ("172.17.0.1",), "1.2.3.4"),  # the Docker bridge gateway, named
        ("172.17.0.3", ("172.17.0.1",), None),  # another container on the same bridge
        ("10.1.2.3", ("10.1.0.0/16",), "1.2.3.4"),  # a named network
        ("10.2.0.1", ("10.1.0.0/16",), None),
        ("127.0.0.1", ("172.17.0.1",), "1.2.3.4"),  # loopback stays trusted
        ("172.17.0.1", ("not-a-network",), None),
    ],
)
def test_a_named_proxy_is_trusted(client: str, proxies: tuple[str, ...], expected: str | None) -> None:
    found = trusted_ip(client, "1.2.3.4", proxies)
    assert (str(found) if found is not None else None) == expected


def test_visitor_keys() -> None:
    v4 = ipaddress.ip_address("1.2.3.4")
    assert visitor_key(v4) == bytes([1, 2, 3, 4])
    assert visitor_key(ipaddress.ip_address("::ffff:1.2.3.4")) == visitor_key(v4)
    a = visitor_key(ipaddress.ip_address("2a01:4f8:1:2:aaaa::1"))
    b = visitor_key(ipaddress.ip_address("2a01:4f8:1:2:bbbb:cccc:dddd:eeee"))
    c = visitor_key(ipaddress.ip_address("2a01:4f8:1:3::1"))
    assert a == b != c and len(a) == 8
