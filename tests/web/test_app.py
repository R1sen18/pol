import re
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from polscan.config import Settings
from polscan.web import routes
from polscan.web.app import HERE, create_app, templates
from polscan.web.deps import Conn

CSP = (
    "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)
# Sent with every response next to the policy above.
HARDENING_HEADERS = {
    "x-frame-options": "DENY",
    "x-content-type-options": "nosniff",
    "referrer-policy": "same-origin",
    "cross-origin-opener-policy": "same-origin",
    "cross-origin-resource-policy": "same-origin",
}


def test_healthz(client):
    assert client.get("/healthz").json() == {"ok": True}


def test_static_vendor_files_are_served(client):
    assert client.get("/static/vendor/htmx.min.js").status_code == 200
    assert client.get("/static/vendor/chart.umd.js").status_code == 200


def test_csp_header_on_every_response(client):
    assert client.get("/healthz").headers["content-security-policy"] == CSP
    assert client.get("/nope").headers["content-security-policy"] == CSP
    assert client.get("/static/app.css").headers["content-security-policy"] == CSP
    assert client.get("/static/nope.js").headers["content-security-policy"] == CSP
    refused = client.post("/healthz", headers={"Origin": "https://evil.example"})
    assert refused.headers["content-security-policy"] == CSP
    refused = client.get("/healthz", headers={"Host": "evil.example"})
    assert refused.headers["content-security-policy"] == CSP


def test_unhandled_error_renders_500_page_with_csp_header(engine):
    app = create_app(engine)

    @app.get("/boom")
    def boom():
        raise RuntimeError("secret detail")

    with TestClient(app, base_url="http://localhost", raise_server_exceptions=False) as c:
        r = c.get("/boom")
    assert r.status_code == 500 and "<nav" in r.text and "secret detail" not in r.text
    assert r.headers["content-security-policy"] == CSP


def test_hardening_headers_on_every_response(client, engine):
    responses = [
        client.get("/healthz"),
        client.get("/nope"),
        client.get("/static/app.css"),
        client.post("/healthz", headers={"Origin": "https://evil.example"}),
        client.get("/healthz", headers={"Host": "evil.example"}),
    ]
    app = create_app(engine)

    @app.get("/boom")
    def boom():
        raise RuntimeError("boom")

    with TestClient(app, base_url="http://localhost", raise_server_exceptions=False) as c:
        responses.append(c.get("/boom"))
    assert [r.status_code for r in responses] == [200, 404, 200, 403, 400, 500]
    for r in responses:
        assert {name: r.headers.get(name) for name in HARDENING_HEADERS} == HARDENING_HEADERS


def test_pages_cannot_be_framed_by_another_site(client):
    # A hostile page that frames the interface could trick the user into clicking "Save" on
    # a review form (clickjacking); `default-src` does not cover framing.
    r = client.get("/")
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"


def test_unknown_route_renders_404_page(client):
    r = client.get("/nope")
    assert r.status_code == 404 and "<nav" in r.text


def test_htmx_indicator_styles_are_disabled(client):
    text = client.get("/nope").text
    assert "includeIndicatorStyles" in text and " style=" not in text


def test_base_template_has_no_inline_script(client):
    text = client.get("/nope").text
    assert re.search(r"<script(?![^>]*\b(src|type=\"application/json\"))", text) is None


def test_base_template_loads_scripts_deferred(client):
    text = client.get("/nope").text
    for name in ("vendor/htmx.min.js", "vendor/chart.umd.js", "charts.js", "sort.js"):
        assert re.search(rf'<script src="/static/{re.escape(name)}" defer></script>', text)


def test_base_template_has_navigation_and_search(client):
    text = client.get("/nope").text
    for path, label in (
        ("/", "Dashboard"),
        ("/signals", "Signals"),
        ("/trades", "Trades"),
        ("/markets", "Markets"),
        ("/stats", "Statistics"),
    ):
        assert f'<a href="{path}">{label}</a>' in text
    assert re.search(r'<form[^>]*action="/search"[^>]*method="get"', text)
    assert 'name="q"' in text


def test_post_with_foreign_origin_is_refused(client):
    r = client.post("/healthz", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_post_with_same_origin_is_not_refused(client):
    r = client.post("/healthz", headers={"Origin": "http://localhost"})
    assert r.status_code == 405
    r = client.post(
        "/healthz", headers={"Host": "127.0.0.1:8000", "Origin": "http://127.0.0.1:8000"}
    )
    assert r.status_code == 405


def test_post_without_origin_is_not_refused(client):
    # Browsers send `Origin` with every cross-site POST; command line clients send none.
    assert client.post("/healthz").status_code == 405


@pytest.mark.parametrize(
    "origin",
    [
        "null",  # sandboxed frame, or a form sent with referrer policy "no-referrer"
        "http://localhost:9999",  # another local application: same host, other port
        "http://localhost.evil.example",
        "http://[::1",  # not a URL
        "",
    ],
)
def test_post_with_other_origin_is_refused(client, origin):
    assert client.post("/healthz", headers={"Origin": origin}).status_code == 403


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
def test_other_state_changing_methods_with_foreign_origin_are_refused(client, method):
    r = client.request(method, "/healthz", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    assert client.request(method, "/healthz").status_code == 405


def test_get_with_foreign_origin_is_served(client):
    assert client.get("/healthz", headers={"Origin": "https://evil.example"}).status_code == 200


@pytest.mark.parametrize("host", ["localhost", "localhost:8000", "127.0.0.1:8011", "LOCALHOST"])
def test_local_host_headers_are_served(client, host):
    assert client.get("/healthz", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize(
    "host", ["evil.example", "evil.example:8000", "localhost.evil.example", "[::1", ""]
)
def test_other_host_headers_are_refused(client, host):
    # A hostile page whose name resolves to 127.0.0.1 (DNS rebinding) arrives with its own name.
    assert client.get("/healthz", headers={"Host": host}).status_code == 400


def test_configured_host_is_served(engine, monkeypatch):
    monkeypatch.setattr("polscan.web.app.get_settings", lambda: Settings(web_host="Scanner.test"))
    with TestClient(create_app(engine), base_url="http://scanner.test:8000") as c:
        assert c.get("/healthz").status_code == 200
        assert c.get("/healthz", headers={"Host": "localhost:8000"}).status_code == 200
        assert c.get("/healthz", headers={"Host": "evil.example"}).status_code == 400


def test_route_modules_are_included_without_editing_the_application(engine, monkeypatch, tmp_path):
    (tmp_path / "zz_probe.py").write_text(
        "from fastapi import APIRouter\n"
        "router = APIRouter()\n"
        "@router.get('/zz-probe')\n"
        "def probe():\n"
        "    return {'probe': True}\n"
    )
    monkeypatch.setattr(routes, "__path__", [*routes.__path__, str(tmp_path)])
    monkeypatch.delitem(sys.modules, "polscan.web.routes.zz_probe", raising=False)
    try:
        with TestClient(create_app(engine), base_url="http://localhost") as c:
            assert c.get("/zz-probe").json() == {"probe": True}
    finally:
        sys.modules.pop("polscan.web.routes.zz_probe", None)
        vars(routes).pop("zz_probe", None)


def test_templates_escape_untrusted_text():
    assert templates.env.autoescape("partials/any.html") is True
    html = templates.get_template("error.html").render(
        status_code=400, detail="<script>alert(1)</script>", q='"><script>alert(2)</script>'
    )
    assert "<script>alert" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert 'value="&#34;&gt;&lt;script&gt;alert(2)&lt;/script&gt;"' in html


def test_no_template_has_safe_filter_inline_style_script_or_handler():
    # The Content-Security-Policy blocks all of these; `|safe` would defeat autoescape.
    forbidden = [
        r"\|\s*safe\b",
        r"\sstyle\s*=",
        r"<style\b",
        r"\son(click|dblclick|change|input|submit|load|error|focus|blur|toggle|key\w+|mouse\w+)\s*=",
        r"\shx-on\b",
        r"javascript:",
        r"<script(?![^>]*\b(src|type=\"application/json\"))",
    ]
    files = sorted(Path(HERE / "templates").rglob("*.html"))
    assert files
    for file in files:
        source = file.read_text()
        for pattern in forbidden:
            assert re.search(pattern, source) is None, f"{file.name}: {pattern}"


def test_htmx_history_reload_asks_for_the_full_page(client):
    # Otherwise HTMX reloads a page missing from its history cache with `HX-Request: true`,
    # gets the list partial and replaces the whole body with it.
    assert re.search(
        r"""<meta name="htmx-config" content='[^']*"historyRestoreAsHxRequest": false""",
        client.get("/nope").text,
    )


def test_pages_say_that_times_are_utc(client):
    assert "All times are UTC." in client.get("/nope").text


def test_conn_commits_before_the_response_is_sent(engine, clean_db):
    # A form POST answers 303; the browser's next GET must already see the change.
    app = create_app(engine)

    @app.post("/probe")
    def probe(conn: Conn):
        conn.execute(text("CREATE TABLE web_deps_probe (x int)"))
        return {}

    seen = []

    async def spy(scope, receive, send):
        async def spy_send(message):
            if message["type"] == "http.response.start":
                with engine.connect() as c:
                    seen.append(c.execute(text("SELECT to_regclass('web_deps_probe')")).scalar())
            await send(message)

        await app(scope, receive, spy_send)

    try:
        with TestClient(spy, base_url="http://localhost") as c:
            assert c.post("/probe").status_code == 200
        assert seen == ["web_deps_probe"]
    finally:
        with engine.begin() as c:
            c.execute(text("DROP TABLE IF EXISTS web_deps_probe"))


def test_conn_is_replaced_by_the_client_fixture(client, conn):
    @client.app.get("/probe")
    def probe(c: Conn):
        return {"same": c is conn}

    assert client.get("/probe").json() == {"same": True}


def test_get_conn_commits_on_success_and_rolls_back_on_error(engine, clean_db):
    from types import SimpleNamespace

    from sqlalchemy import text

    from polscan.web.deps import get_conn

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(engine=engine)))
    gen = get_conn(request)
    c = next(gen)
    c.execute(text("CREATE TABLE web_deps_probe (x int)"))
    try:
        next(gen)
    except StopIteration:
        pass
    gen = get_conn(request)
    c = next(gen)
    c.execute(text("INSERT INTO web_deps_probe VALUES (1)"))
    try:
        gen.throw(RuntimeError("boom"))
    except RuntimeError:
        pass
    with engine.begin() as c:
        assert c.execute(text("SELECT count(*) FROM web_deps_probe")).scalar_one() == 0
        c.execute(text("DROP TABLE web_deps_probe"))
