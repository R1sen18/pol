import re


def test_healthz(client):
    assert client.get("/healthz").json() == {"ok": True}


def test_static_vendor_files_are_served(client):
    assert client.get("/static/vendor/htmx.min.js").status_code == 200
    assert client.get("/static/vendor/chart.umd.js").status_code == 200


def test_csp_header_on_every_response(client):
    csp = "default-src 'self'; img-src 'self' data:"
    assert client.get("/healthz").headers["content-security-policy"] == csp
    assert client.get("/nope").headers["content-security-policy"] == csp
    assert client.get("/static/app.css").headers["content-security-policy"] == csp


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
    for name in ("vendor/htmx.min.js", "vendor/chart.umd.js", "charts.js"):
        assert re.search(rf'<script src="/static/{re.escape(name)}" defer></script>', text)


def test_base_template_has_navigation_and_search(client):
    text = client.get("/nope").text
    for label in ("Dashboard", "Signals", "Trades"):
        assert label in text
    assert re.search(r'<form[^>]*action="/search"[^>]*method="get"', text)
    assert 'name="q"' in text


def test_post_with_foreign_origin_is_refused(client):
    r = client.post("/healthz", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_post_with_same_origin_is_not_refused(client):
    r = client.post("/healthz", headers={"Origin": "http://testserver"})
    assert r.status_code == 405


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
