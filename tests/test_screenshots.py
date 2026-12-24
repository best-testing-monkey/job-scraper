import logging
import struct
import time
import types
from unittest.mock import patch

import pytest

from job_scraper.core.gone import GoneCheck
from job_scraper.core.screenshots import (
    _capture_on_page,
    _is_challenge,
    _png_height,
    _screenshot_with_retry,
    _settle,
    browser_available,
    capture_element,
)

needs_browser = pytest.mark.skipif(
    not browser_available(), reason="Chromium not installed"
)
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


@pytest.fixture
def page_file(tmp_path):
    page = tmp_path / "page.html"
    page.write_text(
        '<nav style="height:500px">NAV</nav>'
        '<div id="job" style="height:300px;width:600px">Job text</div>'
    )
    return page


@pytest.mark.enable_socket
@needs_browser
def test_captures_only_element(tmp_path, page_file):
    out = tmp_path / "out.png"
    assert capture_element(page_file.as_uri(), "#job", str(out)) is True
    data = out.read_bytes()
    assert data.startswith(PNG_MAGIC)
    width, height = struct.unpack(">II", data[16:24])
    assert abs(height - 300) <= 2
    assert abs(width - 600) <= 2


@pytest.mark.enable_socket
@needs_browser
def test_missing_selector_returns_false(tmp_path, page_file):
    out = tmp_path / "out.png"
    assert capture_element(page_file.as_uri(), "#nope", str(out), timeout_ms=500) is False
    assert not out.exists()


@pytest.mark.enable_socket
@needs_browser
def test_missing_page_returns_false(tmp_path):
    out = tmp_path / "out.png"
    url = (tmp_path / "missing.html").as_uri()
    assert capture_element(url, "#job", str(out), timeout_ms=2000) is False
    assert not out.exists()


def test_never_raises_when_playwright_fails(tmp_path, caplog):
    out = tmp_path / "out.png"
    with patch(
        "job_scraper.core.screenshots.sync_playwright",
        side_effect=RuntimeError("boom"),
    ), caplog.at_level(logging.WARNING):
        assert capture_element("file:///x.html", "#a", str(out)) is False
    assert "file:///x.html" in caplog.text and "boom" in caplog.text


@pytest.mark.enable_socket
def test_browser_available_returns_bool():
    assert isinstance(browser_available(), bool)


_OVERLAY = (
    '<div id="CybotCookiebotDialog" style="position:fixed;inset:0;background:red"></div>'
)
_JOB_TEXT = '<p style="height:100px;margin:0;background:#00f">Job text</p>'
_FORM = '<div class="contact-info" style="height:150px;background:#0f0">Apply</div>'


@pytest.mark.enable_socket
@needs_browser
def test_hide_selectors_hide_overlay_and_form(tmp_path):
    import zlib

    full = tmp_path / "full.html"
    full.write_text(
        f'<body style="overflow:hidden">{_OVERLAY}'
        f'<div id="job" style="width:600px">{_JOB_TEXT}{_FORM}</div></body>'
    )
    plain = tmp_path / "plain.html"
    plain.write_text(f'<div id="job" style="width:600px">{_JOB_TEXT}</div>')
    out1, out2 = tmp_path / "o1.png", tmp_path / "o2.png"
    assert capture_element(
        full.as_uri(), "#job", str(out1), hide_selectors=("div.contact-info",)
    )
    assert capture_element(plain.as_uri(), "#job", str(out2))
    h1 = struct.unpack(">II", out1.read_bytes()[16:24])[1]
    h2 = struct.unpack(">II", out2.read_bytes()[16:24])[1]
    assert abs(h1 - h2) <= 2
    # no pure-red pixel anywhere: decode the PNG (8-bit RGB/RGBA, non-interlaced)
    data = out1.read_bytes()
    width, height, depth, ctype = struct.unpack(">IIBB", data[16:26])
    assert depth == 8 and ctype in (2, 6)
    bpp = 3 if ctype == 2 else 4
    idat, pos = b"", 8
    while pos < len(data):
        n, typ = struct.unpack(">I4s", data[pos : pos + 8])
        if typ == b"IDAT":
            idat += data[pos + 8 : pos + 8 + n]
        pos += 12 + n
    raw = zlib.decompress(idat)
    stride = width * bpp
    prev = bytearray(stride)
    for y in range(height):
        row = bytearray(raw[y * (stride + 1) + 1 : (y + 1) * (stride + 1)])
        ft = raw[y * (stride + 1)]
        for i in range(stride):
            a = row[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            if ft == 1:
                row[i] = (row[i] + a) & 255
            elif ft == 2:
                row[i] = (row[i] + b) & 255
            elif ft == 3:
                row[i] = (row[i] + (a + b) // 2) & 255
            elif ft == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                row[i] = (row[i] + pr) & 255
        prev = row
        for x in range(width):
            r, g, bl = row[x * bpp : x * bpp + 3]
            assert not (r > 200 and g < 60 and bl < 60), "red overlay pixel found"


_PRE_ACTION_PAGE = (
    '<div id="job"><p>short</p>'
    "<button id=\"more\" onclick=\"document.getElementById('full').style.display='block';"
    'this.remove()">Show more</button>'
    '<div id="full" style="display:none;height:400px">full text</div></div>'
)


@pytest.mark.enable_socket
@needs_browser
def test_pre_actions_click_expands_content(tmp_path):
    page = tmp_path / "pre.html"
    page.write_text(_PRE_ACTION_PAGE)
    out1, out2 = tmp_path / "plain.png", tmp_path / "clicked.png"
    assert capture_element(page.as_uri(), "#job", str(out1), min_height=0) is True
    assert capture_element(
        page.as_uri(), "#job", str(out2), pre_actions=("button#more",)
    ) is True
    assert _png_height(out2) >= _png_height(out1) + 350  # +400px block minus the removed button


@pytest.mark.enable_socket
@needs_browser
def test_missing_pre_action_does_not_fail_capture(tmp_path):
    page = tmp_path / "pre.html"
    page.write_text(_PRE_ACTION_PAGE)
    out = tmp_path / "out.png"
    assert capture_element(
        page.as_uri(), "#job", str(out), pre_actions=("button#does-not-exist",), min_height=0
    ) is True
    assert out.exists()


def test_adapters_default_screenshot_pre_actions_empty():
    from job_scraper.sites.registry import SITE_REGISTRY

    overrides = {"wearedevelopers": ("#tru_deselect_btn",)}
    for name, cls in SITE_REGISTRY.items():
        assert isinstance(cls.screenshot_pre_actions, tuple)
        assert cls.screenshot_pre_actions == overrides.get(name, ())


def test_is_challenge_cases():
    def resp(status, headers=None):
        return types.SimpleNamespace(status=status, headers=headers or {})

    assert _is_challenge(resp(200, {"cf-mitigated": "challenge"}), "x") is True
    assert _is_challenge(resp(403), "Just a moment...") is True
    assert _is_challenge(resp(403), "Forbidden") is False
    assert _is_challenge(None, "Just a moment...") is False


@pytest.mark.enable_socket
@needs_browser
def test_skip_selectors_skip_gate_page(tmp_path):
    page = tmp_path / "gate.html"
    page.write_text('<div class="gate">log in</div><div id="job">text</div>')
    out1, out2 = tmp_path / "skipped.png", tmp_path / "saved.png"
    assert capture_element(
        page.as_uri(), "#job", str(out1), skip_selectors=("div.gate",)
    ) is None
    assert not out1.exists()
    assert capture_element(page.as_uri(), "#job", str(out2), min_height=0) is True


def test_adapters_default_screenshot_skip_selectors_empty():
    from job_scraper.sites.registry import SITE_REGISTRY

    for site_id, cls in SITE_REGISTRY.items():
        assert isinstance(cls.screenshot_skip_selectors, tuple)
        if site_id not in ("ictergezocht", "itaq"):  # gate pages, empty postings
            assert cls.screenshot_skip_selectors == ()


def _retry_page(first_exc):
    from unittest.mock import MagicMock

    page = MagicMock()
    shot = page.locator.return_value.first.screenshot
    shot.side_effect = [first_exc, None]
    return page, shot


def test_retry_on_detach_succeeds_second_attempt():
    page, shot = _retry_page(Exception("Element is not attached to the DOM"))
    _screenshot_with_retry(page, "#job", "x.png", 1000)
    assert shot.call_count == 2
    page.wait_for_timeout.assert_called_once_with(500)


def test_other_error_fails_after_one_attempt():
    page, shot = _retry_page(Exception("boom"))
    with pytest.raises(Exception, match="boom"):
        _screenshot_with_retry(page, "#job", "x.png", 1000)
    assert shot.call_count == 1
    page.wait_for_timeout.assert_not_called()


@pytest.mark.enable_socket
@needs_browser
def test_capture_survives_element_replaced_after_load(tmp_path):
    page = tmp_path / "swap.html"
    page.write_text(
        '<div id="job" style="height:200px;width:400px">Job text</div>'
        "<script>setTimeout(function(){var o=document.getElementById('job');"
        "var n=o.cloneNode(true);o.replaceWith(n);},50);</script>"
    )
    out = tmp_path / "out.png"
    assert capture_element(page.as_uri(), "#job", str(out)) is True
    assert out.read_bytes().startswith(PNG_MAGIC)


# --- stealth path (StealthyFetcher) -------------------------------------


class _FakeLocator:
    def __init__(self, page):
        self.page = page
        self.first = self

    def screenshot(self, path):
        if self.page.fail:
            raise RuntimeError("shot failed")
        open(path, "wb").write(PNG_MAGIC)

    def count(self):
        return 0

    def bounding_box(self):
        return {"height": 300, "width": 600}


class _FakePage:
    def __init__(self, title="Job", fail=False):
        self._title = title
        self.fail = fail

    def set_viewport_size(self, size):
        pass

    def title(self):
        return self._title

    def add_style_tag(self, content):
        pass

    def wait_for_selector(self, selector, timeout):
        pass

    def wait_for_timeout(self, ms):
        pass

    def locator(self, selector):
        return _FakeLocator(self)


def _fake_fetch(monkeypatch, page, status=200, headers=None):
    from scrapling.fetchers import StealthyFetcher

    seen = {}

    def fetch(url, **kwargs):
        seen.update(kwargs)
        kwargs["page_action"](page)
        return types.SimpleNamespace(
            status=status,
            headers=headers or {},
            css=lambda q: types.SimpleNamespace(get=lambda: page.title()),
        )

    monkeypatch.setattr(StealthyFetcher, "fetch", staticmethod(fetch))
    return seen


def test_stealth_saves_via_stealthy_fetcher(tmp_path, monkeypatch):
    out = tmp_path / "o.png"
    seen = _fake_fetch(monkeypatch, _FakePage())
    assert capture_element("https://x/", "#a", str(out), stealth=True) is True
    assert out.read_bytes().startswith(PNG_MAGIC)
    assert seen["headless"] is True
    assert "solve_cloudflare" not in seen


def test_stealth_screenshot_error_returns_false(tmp_path, monkeypatch):
    out = tmp_path / "o.png"
    _fake_fetch(monkeypatch, _FakePage(fail=True))
    assert capture_element("https://x/", "#a", str(out), stealth=True) is False
    assert not out.exists()


def test_stealth_challenge_returns_none(tmp_path, monkeypatch):
    out = tmp_path / "o.png"
    seen = _fake_fetch(
        monkeypatch, _FakePage(title="Just a moment..."), status=403
    )
    assert capture_element("https://x/", "#a", str(out), stealth=True) is None
    assert not out.exists()
    assert "solve_cloudflare" not in seen


def test_stealth_challenge_header_discards_file(tmp_path, monkeypatch):
    out = tmp_path / "o.png"
    _fake_fetch(monkeypatch, _FakePage(), headers={"cf-mitigated": "challenge"})
    assert capture_element("https://x/", "#a", str(out), stealth=True) is None
    assert not out.exists()


def test_stealth_fetch_exception_returns_false(tmp_path, monkeypatch):
    from scrapling.fetchers import StealthyFetcher

    def boom(url, **kw):
        raise RuntimeError("launch failed")

    monkeypatch.setattr(StealthyFetcher, "fetch", staticmethod(boom))
    assert (
        capture_element("https://x/", "#a", str(tmp_path / "o.png"), stealth=True)
        is False
    )


# --- min_height filter (E16-S02) --------------------------------------------


def test_png_height_reads_valid_png(tmp_path):
    # Valid PNG header with height 65
    png = tmp_path / "test.png"
    header = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8 + struct.pack(">II", 640, 65) + b"\x00" * 100
    png.write_bytes(header)
    assert _png_height(png) == 65


def test_png_height_returns_none_for_missing_file(tmp_path):
    assert _png_height(tmp_path / "nonexistent.png") is None


def test_png_height_returns_none_for_invalid_png(tmp_path):
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"not a png")
    assert _png_height(bad) is None


def test_png_height_returns_none_for_short_file(tmp_path):
    short = tmp_path / "short.png"
    short.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 10)
    assert _png_height(short) is None


@pytest.mark.enable_socket
@needs_browser
def test_min_height_skips_short_element(tmp_path):
    page = tmp_path / "short.html"
    page.write_text('<div id="job" style="height:60px;width:600px">Short</div>')
    out = tmp_path / "out.png"
    assert capture_element(page.as_uri(), "#job", str(out)) is None
    assert not out.exists()


@pytest.mark.enable_socket
@needs_browser
def test_min_height_zero_captures_short_element(tmp_path):
    page = tmp_path / "short.html"
    page.write_text('<div id="job" style="height:60px;width:600px">Short</div>')
    out = tmp_path / "out.png"
    assert capture_element(page.as_uri(), "#job", str(out), min_height=0) is True
    assert out.exists()
    h = _png_height(out)
    assert h is not None and h < 100


@pytest.mark.enable_socket
@needs_browser
def test_min_height_does_not_skip_tall_element(tmp_path):
    page = tmp_path / "tall.html"
    page.write_text('<div id="job" style="height:300px;width:600px">Tall</div>')
    out = tmp_path / "out.png"
    assert capture_element(page.as_uri(), "#job", str(out)) is True
    assert out.exists()


def test_stealth_min_height_skips_short_element_by_bounding_box(tmp_path, monkeypatch):
    out = tmp_path / "o.png"

    class _ShortFakeLocator:
        def __init__(self, page):
            self.page = page
            self.first = self

        def bounding_box(self):
            return {"height": 40, "width": 600}

        def screenshot(self, path):
            if self.page.fail:
                raise RuntimeError("shot failed")
            open(path, "wb").write(PNG_MAGIC)

        def count(self):
            return 0

        def scroll_into_view_if_needed(self, timeout):
            pass

        def is_visible(self):
            return True

    class _ShortFakePage:
        def __init__(self):
            self.fail = False

        def set_viewport_size(self, size):
            pass

        def title(self):
            return "Job"

        def add_style_tag(self, content):
            pass

        def wait_for_selector(self, selector, timeout):
            pass

        def wait_for_timeout(self, ms):
            pass

        def wait_for_function(self, js, arg, timeout):
            pass

        def locator(self, selector):
            return _ShortFakeLocator(self)

    seen = _fake_fetch(monkeypatch, _ShortFakePage())
    assert capture_element("https://x/", "#a", str(out), stealth=True) is None
    assert not out.exists()


# --- settle wait (E16-S01) ------------------------------------------------


def _centre_pixel(browser_page, png_path):
    import base64

    b64 = base64.b64encode(png_path.read_bytes()).decode()
    browser_page.goto("about:blank")
    return browser_page.evaluate(
        """(src) => new Promise((resolve, reject) => {
            const img = new Image();
            img.onload = () => {
                const c = document.createElement('canvas');
                c.width = img.width; c.height = img.height;
                const ctx = c.getContext('2d');
                ctx.drawImage(img, 0, 0);
                resolve(Array.from(ctx.getImageData(
                    Math.floor(img.width / 2), Math.floor(img.height / 2), 1, 1).data));
            };
            img.onerror = () => reject(new Error('decode failed'));
            img.src = src;
        })""",
        "data:image/png;base64," + b64,
    )


def _centre_of_capture(tmp_path, html):
    from playwright.sync_api import sync_playwright

    page = tmp_path / "fade.html"
    page.write_text(html)
    out = tmp_path / "fade.png"
    assert capture_element(page.as_uri(), "#job", str(out)) is True
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            return _centre_pixel(browser.new_page(), out)
        finally:
            browser.close()


@pytest.mark.enable_socket
@needs_browser
def test_settle_waits_for_scroll_triggered_fade(tmp_path):
    html = (
        '<div style="height:3000px"></div>'
        '<div id="job" style="background:#000;width:600px;height:300px;'
        'opacity:0;transition:opacity 600ms"></div>'
        "<script>new IntersectionObserver(function(es){es.forEach(function(e){"
        "if(e.isIntersecting){e.target.style.opacity=1;}});})"
        ".observe(document.getElementById('job'));</script>"
    )
    r, g, b, _a = _centre_of_capture(tmp_path, html)
    assert r < 30 and g < 30 and b < 30


@pytest.mark.enable_socket
@needs_browser
def test_settle_waits_for_ancestor_fade(tmp_path):
    html = (
        "<style>@keyframes fi{from{opacity:0}to{opacity:1}}"
        "#wrap{animation:fi 600ms}</style>"
        '<div id="wrap"><div id="job" style="background:#000;width:600px;'
        'height:300px"></div></div>'
    )
    r, g, b, _a = _centre_of_capture(tmp_path, html)
    assert r < 30 and g < 30 and b < 30


@pytest.mark.enable_socket
@needs_browser
def test_settle_has_no_delay_on_static_page(page_file):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.goto(page_file.as_uri())
            start = time.perf_counter()
            _settle(page, "#job")
            assert time.perf_counter() - start < 1.5  # well under _settle's 3 s wait
        finally:
            browser.close()


def test_settle_never_raises():
    from unittest.mock import MagicMock

    page = MagicMock()
    page.locator.return_value.first.scroll_into_view_if_needed.side_effect = Exception("x")
    page.wait_for_function.side_effect = Exception("timeout")
    assert _settle(page, "#job") is None
    page.wait_for_timeout.assert_called_once_with(100)


# --- gone-page skipping (E16-S12) ----------------------------------------


class _GonePage(_FakePage):
    def __init__(self, url="https://s.test/jobs/123", title="Job"):
        super().__init__(title=title)
        self.url = url
        self.calls = []

    def wait_for_selector(self, selector, timeout):
        self.calls.append("wait_for_selector")

    def add_style_tag(self, content):
        self.calls.append("add_style_tag")


def _gone_run(tmp_path, page, status, gone_check):
    out = tmp_path / "o.png"
    out.write_bytes(b"stale")
    response = types.SimpleNamespace(status=status, headers={})
    result = _capture_on_page(
        page, response, "https://s.test/jobs/123", "#a", str(out), 1000,
        (), (), (), 100, gone_check,
    )
    return result, out


@pytest.mark.parametrize("status", [404, 410])
def test_gone_http_status_skips(tmp_path, status):
    page = _GonePage()
    result, out = _gone_run(tmp_path, page, status, GoneCheck())
    assert result is None
    assert not out.exists()
    assert page.calls == []


def test_gone_unrelated_redirect_skips(tmp_path):
    page = _GonePage(url="https://s.test/jobs")
    result, out = _gone_run(tmp_path, page, 200, GoneCheck("123", ("/jobs",)))
    assert result is None
    assert not out.exists()
    assert page.calls == []


def test_gone_title_marker_skips(tmp_path):
    page = _GonePage(title="Job Not Found")
    result, out = _gone_run(
        tmp_path, page, 200, GoneCheck(gone_markers=("not found",))
    )
    assert result is None
    assert not out.exists()
    assert page.calls == []


def test_gone_check_none_keeps_old_flow_on_404(tmp_path):
    page = _GonePage()
    result, _ = _gone_run(tmp_path, page, 404, None)
    assert "wait_for_selector" in page.calls
    assert result is True


def test_gone_check_normal_page_continues(tmp_path):
    page = _GonePage()
    result, out = _gone_run(
        tmp_path, page, 200, GoneCheck("123", ("/jobs",), ("not found",))
    )
    assert "wait_for_selector" in page.calls
    assert result is True
    assert out.exists()


def test_gone_check_fake_without_status_or_url_never_triggers(tmp_path):
    out = tmp_path / "o.png"
    result = _capture_on_page(
        _FakePage(), None, "https://s.test/jobs/123", "#a", str(out), 1000,
        (), (), (), 100, GoneCheck("123", ("/jobs",)),
    )
    assert result is True


def _gone_fetch(monkeypatch, page, status, final_url):
    from scrapling.fetchers import StealthyFetcher

    def fetch(url, **kwargs):
        kwargs["page_action"](page)
        return types.SimpleNamespace(
            status=status,
            url=final_url,
            headers={},
            css=lambda q: types.SimpleNamespace(get=lambda: page.title()),
        )

    monkeypatch.setattr(StealthyFetcher, "fetch", staticmethod(fetch))


def test_stealth_gone_404_returns_none_and_removes_file(tmp_path, monkeypatch):
    out = tmp_path / "o.png"
    _gone_fetch(monkeypatch, _FakePage(), 404, "https://s.test/jobs/123")
    assert (
        capture_element(
            "https://s.test/jobs/123", "#a", str(out), stealth=True,
            gone_check=GoneCheck(),
        )
        is None
    )
    assert not out.exists()


def test_stealth_gone_redirect_returns_none(tmp_path, monkeypatch):
    out = tmp_path / "o.png"
    _gone_fetch(monkeypatch, _FakePage(), 200, "https://s.test/jobs")
    assert (
        capture_element(
            "https://s.test/jobs/123", "#a", str(out), stealth=True,
            gone_check=GoneCheck("123", ("/jobs",)),
        )
        is None
    )
    assert not out.exists()


def test_stealth_live_page_with_gone_check_saves(tmp_path, monkeypatch):
    out = tmp_path / "o.png"
    _gone_fetch(monkeypatch, _FakePage(), 200, "https://s.test/jobs/123")
    assert (
        capture_element(
            "https://s.test/jobs/123", "#a", str(out), stealth=True,
            gone_check=GoneCheck("123", ("/jobs",)),
        )
        is True
    )
    assert out.read_bytes().startswith(PNG_MAGIC)
