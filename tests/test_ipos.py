"""IPO data from small stand-ins for INDmoney's public pages and NSE's share list."""

import json
import os
import threading
from datetime import date, datetime, timedelta
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from scanner import ipos
from scanner.market import IST

NOW = datetime(2026, 12, 29, 11, 0, tzinfo=IST)
HEADER = "SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING, PAID UP VALUE, ISIN NUMBER"
SHARES = [
    "DONE,Done Ltd,EQ,28-DEC-2026,5,INE000000001",
    "DONE-RE,Done Ltd-RE,BE,28-DEC-2026,1,INE000000009",
]


def row(slug="done-ipo", status="closed", qib=178, **changes):
    found = {
        "slug": slug, "name": slug.replace("-ipo", "").title(), "symbol": "DONE", "status": status,
        "ipo_type": "RETAIL", "opening_date": "2026-12-18", "closing_date": "2026-12-22",
        "issue_size": 1100, "min_price": 512, "max_price": 539,
        "subscription_details": {"total_subscribed": 103.27, "rii_subscribed": 25.199,
                                 "qib_subscribed": qib, "nii_subscribed": 121.032},
        "general_info": {"isin": "INE000000001", "ipo_doc": "https://www.sebi.gov.in/a.html"},
        "ipo_application_timeline": {"listing_date": "2026-12-28"},
    }
    found.update(changes)
    return found


def upcoming_row(slug="later-ipo"):
    return {
        "slug": slug, "name": "Later", "status": "upcoming", "ipo_type": "RETAIL",
        "subscription_details": dict.fromkeys(
            ("total_subscribed", "rii_subscribed", "qib_subscribed", "nii_subscribed"), 0),
        "general_info": {"isin": "1c9dd73a-e3ef-4af6-9fdd-dbbe539b26cf"},
    }


def detail(found, updated="23 Dec 2026, 12:03AM", **changes):
    subscription = dict(found["subscription_details"])
    if updated:
        subscription["last_updated_at"] = updated
    chart = [{"data": [{"list": [{"value": -12.5, "x_axis": "FY24"}]}]}]
    return {**found, "subscription_details": subscription,
            "financial_details": [{"label": "Total Profit", "list": chart}], **changes}


def page(**props):
    data = json.dumps({"props": {"pageProps": props}})
    return f'<html><script id="__NEXT_DATA__" type="application/json">{data}</script></html>'.encode()


class Site:
    """Answers by URL ending. `asked` lists what was requested."""

    def __init__(self):
        opened = row("open-ipo", "ongoing", 0.171, opening_date="2026-12-28",
                     closing_date="2026-12-30", symbol="OPEN", general_info={},
                     ipo_type="RETAIL")
        self.upcoming = [upcoming_row()]
        self.closed = [row()]
        self.opened = [{"key": "open-ipo", "name": "Open", "type": "Mainboard"}]
        self.live = 1
        self.details = {"done-ipo": detail(row()), "open-ipo": detail(opened, "29 Dec 2026, 11:12AM"),
                        "later-ipo": detail(upcoming_row(), None)}
        self.shares = [HEADER, *SHARES]
        self.answers = {}  # by URL ending, served instead: (status, body) or an exception
        self.asked = []

    def __call__(self, url):
        name = url.removeprefix(ipos.SITE)
        self.asked.append(name)
        for ending, answer in self.answers.items():
            if url.endswith(ending):
                if isinstance(answer, Exception):
                    raise answer
                return answer
        if url == ipos.NSE_URL:
            return 200, "\n".join(self.shares).encode()
        if name == "/ipo/upcoming":
            return 200, page(initialApiRows=self.upcoming)
        if name == "/ipo/closed":
            return 200, page(initialApiRows=self.closed)
        if name == "/ipo":
            return 200, page(openIpos=self.opened, upcomingIpos=[], closedIpos=[],
                             dashboardStats={"live_ipo_count": self.live})
        slug = name.removeprefix("/ipo/")
        if slug in self.details:
            return 200, page(ipoData=self.details[slug])
        return 404, b""


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(ipos.clock, "sleep", lambda seconds: None)


def by_slug(book):
    return {ipo.slug: ipo for ipo in book.ipos}


def test_pages_are_read(tmp_path):
    book = ipos.refresh(tmp_path, NOW, Site())
    assert book.problems == [] and not book.failed and book.fetched_at == NOW
    found = by_slug(book)
    done, opened, later = found["done-ipo"], found["open-ipo"], found["later-ipo"]
    assert (done.nse_symbol, done.nse_listing_date) == ("DONE", date(2026, 12, 28))
    assert done.qib == Decimal("178") and done.final and ipos.final_qib(done) == Decimal("178")
    assert done.financials == {"Total Profit": {"FY24": Decimal("-12.5")}}
    assert (opened.board, opened.qib, opened.final) == ("mainboard", Decimal("0.171"), False)
    assert ipos.stage(opened, NOW.date()) == "open"
    assert (later.open_date, later.price_min, later.size_crore, later.page_symbol, later.isin) == (
        None, None, None, None, None)
    assert ipos.stage(later, NOW.date()) == "upcoming"


def renamed_qib():
    found = row()
    found["subscription_details"] = {
        k.replace("qib_", "q_"): v for k, v in found["subscription_details"].items()}
    return found


@pytest.mark.parametrize("ending, answer", [
    ("/ipo/closed", (200, b"<html></html>")),
    ("/ipo/closed", (200, b'<script id="__NEXT_DATA__">{oops</script>')),
    ("/ipo/closed", (200, page(rows=[]))),
    ("/ipo/closed", (200, page(initialApiRows=[]))),
    ("/ipo/closed", (200, page(initialApiRows=[renamed_qib()]))),
    ("/ipo/closed", (200, page(initialApiRows=[row(qib="178")]))),
    ("/ipo", (200, page(openIpos=[], upcomingIpos=[], closedIpos=[],
                        dashboardStats={"live_ipo_count": 5}))),
    ("/ipo/closed", (302, b"")),
    ("/ipo/done-ipo", (200, page(ipoData=detail(row("other-ipo"))))),
    ("/ipo/done-ipo", (200, page(ipoData=detail(row(), financial_details=[{"label": "x"}])))),
])
def test_a_changed_layout_is_reported_and_keeps_what_was_saved(tmp_path, ending, answer):
    site = Site()
    site.details["done-ipo"] = detail(row(), updated=None)  # not final, so it is read again
    before = by_slug(ipos.refresh(tmp_path, NOW, site))
    site.answers[ending] = answer
    later = NOW + timedelta(hours=4)
    book = ipos.refresh(tmp_path, later, site)
    assert len(book.problems) == 1 and book.problems[0].startswith("IPO list: ")
    after = by_slug(book)
    assert set(after) == set(before)
    assert after["done-ipo"].qib == 178 and after["done-ipo"].financials
    assert book.failed == (ending in ("/ipo/closed", "/ipo"))
    assert book.fetched_at == (NOW if book.failed else later)


def test_one_bad_row_does_not_lose_the_others(tmp_path):
    site = Site()
    site.closed = [row(), row("bad-ipo", closing_date="soon")]
    book = ipos.refresh(tmp_path, NOW, site)
    assert "done-ipo" in by_slug(book) and "bad-ipo" not in by_slug(book)
    assert book.problems == [
        "IPO list: 1 row(s) of indmoney.com/ipo/closed could not be read, "
        "first bad-ipo: unreadable closing_date."
    ]


@pytest.mark.parametrize("updated, read, total, final", [
    ("22 Dec 2026, 04:59PM", "2026-12-23", 103, False),
    ("22 Dec 2026, 05:00PM", "2026-12-22", 103, False),
    ("22 Dec 2026, 05:00PM", "2026-12-23", 0, False),
    ("22 Dec 2026, 05:00PM", "2026-12-23", 103, True),
])
def test_final_figures(tmp_path, updated, read, total, final):
    site = Site()
    found = row()
    found["subscription_details"]["total_subscribed"] = total
    site.closed, site.details["done-ipo"] = [found], detail(found, updated)
    now = datetime.fromisoformat(f"{read}T18:00+05:30")
    done = by_slug(ipos.refresh(tmp_path, now, site))["done-ipo"]
    assert done.final is final
    assert ipos.final_qib(done) == (178 if final else None)


def test_final_figures_never_change(tmp_path):
    site = Site()
    ipos.refresh(tmp_path, NOW, site)
    site.closed = [row(qib=1)]
    site.asked.clear()
    done = by_slug(ipos.refresh(tmp_path, NOW + timedelta(days=2), site))["done-ipo"]
    assert done.qib == 178 and done.final
    assert "/ipo/done-ipo" not in site.asked and "/ipo/open-ipo" in site.asked


@pytest.mark.parametrize("broken", [False, True])
def test_nothing_is_fetched_within_15_minutes(tmp_path, broken):
    site = Site()
    if broken:
        site.answers["/ipo/upcoming"] = (500, b"")
    first = ipos.refresh(tmp_path, NOW, site)
    site.asked.clear()
    assert ipos.refresh(tmp_path, NOW + timedelta(minutes=14), site) == first
    assert site.asked == []
    ipos.refresh(tmp_path, NOW + timedelta(minutes=15), site)
    assert site.asked[:3] == ["/ipo/upcoming", "/ipo/closed", "/ipo"]


def many_open(count):
    site = Site()
    site.opened = [
        {"key": f"o{i}-ipo", "name": f"O{i}", "type": "Mainboard"} for i in range(count)]
    site.upcoming = [upcoming_row()]
    return site


def detail_requests(site):
    return [name for name in site.asked if name.count("/") == 2
            and name not in ("/ipo/upcoming", "/ipo/closed")]


def test_at_most_40_detail_pages(tmp_path):
    site = many_open(60)
    ipos.refresh(tmp_path, NOW, site)
    assert len(detail_requests(site)) == 40


@pytest.mark.parametrize("days_ago, asked_again", [(122, True), (123, False)])
def test_a_refused_detail_page_is_tried_again_after_an_hour(tmp_path, days_ago, asked_again):
    """Seen live: one HTTP 403 must not leave an IPO unchecked for its whole trading window."""
    site = Site()
    closing = NOW.date() - timedelta(days=days_ago)
    done = row(opening_date=str(closing - timedelta(days=2)), closing_date=str(closing))
    site.closed, site.details["done-ipo"] = [done], detail(done)
    site.answers["/ipo/done-ipo"] = (403, b"")
    book = ipos.refresh(tmp_path, NOW, site)
    assert "Done" in book.problems[0] and ipos.final_qib(by_slug(book)["done-ipo"]) is None

    del site.answers["/ipo/done-ipo"]
    site.asked.clear()
    ipos.refresh(tmp_path, NOW + timedelta(minutes=30), site)
    assert "/ipo/done-ipo" not in site.asked
    book = ipos.refresh(tmp_path, NOW + timedelta(minutes=61), site)
    assert ("/ipo/done-ipo" in site.asked) is asked_again
    assert (ipos.final_qib(by_slug(book)["done-ipo"]) == 178) is asked_again


def test_no_detail_page_is_started_after_60_seconds(tmp_path, monkeypatch):
    seconds = [0]
    monkeypatch.setattr(ipos.clock, "monotonic", lambda: seconds[0])
    site = many_open(10)

    def slow(url):
        seconds[0] += 10
        return site(url)

    ipos.refresh(tmp_path, NOW, slow)
    assert len(detail_requests(site)) == 3  # after 40 seconds of lists, at 40, 50 and 60


def test_the_attempt_is_saved_first_and_nothing_is_fetched_if_it_cannot_be(tmp_path, monkeypatch):
    def fetch(url):
        saved = json.loads((tmp_path / ipos.IPOS_FILE).read_text("utf-8"))
        assert saved["attempted_at"] == str(NOW)
        raise OSError

    ipos.refresh(tmp_path, NOW, fetch)

    def refuse(*args):
        raise PermissionError

    monkeypatch.setattr(ipos, "_write", refuse)
    site = Site()
    book = ipos.refresh(tmp_path, NOW + timedelta(hours=1), site)
    assert site.asked == [] and book.failed
    assert "could not be saved (PermissionError), so nothing was fetched" in book.problems[-1]


def test_a_lost_connection_ends_the_round(tmp_path):
    site = Site()
    ipos.refresh(tmp_path, NOW, site)
    os.utime(tmp_path / ipos.NSE_FILE, (0, 0))
    site.asked.clear()
    site.answers["/ipo/upcoming"] = TimeoutError()
    book = ipos.refresh(tmp_path, NOW + timedelta(hours=5), site)
    assert site.asked == ["/ipo/upcoming"]
    assert book.failed and book.fetched_at == NOW and len(book.ipos) == 3
    assert book.problems == [
        "IPO list: indmoney.com/ipo/upcoming could not be read (TimeoutError). "
        "The list saved on 29 Dec 2026 11:00 IST is used."
    ]


def test_nse_list(tmp_path):
    site = Site()
    path = tmp_path / ipos.NSE_FILE
    ipos.refresh(tmp_path, NOW, site)
    ipos.refresh(tmp_path, NOW + timedelta(hours=1), site)
    assert site.asked.count(ipos.NSE_URL) == 1

    good = path.read_bytes()
    os.utime(path, (ipos.clock.time() - 5 * 3600,) * 2)
    site.answers[ipos.NSE_URL] = (200, b"<html>blocked</html>")
    book = ipos.refresh(tmp_path, NOW + timedelta(hours=2), site)
    assert path.read_bytes() == good
    assert book.problems[0].startswith("NSE share list could not be read (a needed column")

    del site.answers[ipos.NSE_URL]
    site.shares = [HEADER, "NEWNAME,Done Ltd,EQ,28-DEC-2026,5,INE999999999"]  # the ISIN changed
    done = by_slug(ipos.refresh(tmp_path, NOW + timedelta(hours=3), site))["done-ipo"]
    assert done.nse_symbol == "DONE"


def test_only_the_isin_matches(tmp_path):
    site = Site()
    site.shares = [HEADER, SHARES[1], "DONE,Done,EQ,28-DEC-2026,5,INE999999999"]
    assert by_slug(ipos.refresh(tmp_path, NOW, site))["done-ipo"].nse_symbol is None


def test_save_and_load(tmp_path):
    site = Site()
    book = ipos.refresh(tmp_path, NOW, site)
    assert ipos.load(tmp_path) == book
    site.closed, site.details["next-ipo"] = [row("next-ipo")], detail(row("next-ipo"))
    assert "done-ipo" in by_slug(ipos.refresh(tmp_path, NOW + timedelta(hours=1), site))

    (tmp_path / ipos.IPOS_FILE).write_text("{broken", "utf-8")
    assert ipos.load(tmp_path).problems == [ipos.UNREADABLE]
    book = ipos.refresh(tmp_path, NOW, site)
    assert book.problems == [ipos.DAMAGED] and book.ipos
    assert (tmp_path / ipos.BAD_FILE).read_text("utf-8") == "{broken"


@pytest.mark.parametrize("link", ["javascript:alert(1)", "http://a.example/x", "https://", "https://a b"])
def test_only_https_prospectus_links_are_kept(tmp_path, link):
    site = Site()
    found = row(general_info={"ipo_doc": link})
    site.closed, site.details["done-ipo"] = [found], detail(found)
    assert by_slug(ipos.refresh(tmp_path, NOW, site))["done-ipo"].prospectus is None


def test_public_get_sends_no_token():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.headers["Authorization"])
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"body")

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    try:
        assert ipos.public_get(f"http://127.0.0.1:{server.server_port}/ipo") == (200, b"body")
    finally:
        server.shutdown()
        server.server_close()
    assert seen == [None]


def test_no_detail_page_of_an_sme_ipo_is_asked_for(tmp_path):
    site = Site()
    site.closed = [row(), row("small-ipo", ipo_type="SME", symbol="SMALL")]
    site.upcoming = [upcoming_row(), {**upcoming_row("tiny-ipo"), "ipo_type": "SME"}]
    site.opened += [{"key": "micro-ipo", "name": "Micro", "type": "SME"}]
    site.live = 2
    book = ipos.refresh(tmp_path, NOW, site)
    found = by_slug(book)
    assert [found[s].board for s in ("small-ipo", "tiny-ipo", "micro-ipo")] == ["sme"] * 3
    assert sorted(detail_requests(site)) == [
        "/ipo/done-ipo", "/ipo/later-ipo", "/ipo/open-ipo"]
    assert book.problems == []


def test_a_bad_sme_row_on_a_page_is_no_problem_line(tmp_path):
    site = Site()
    site.closed = [row(), row("small-ipo", ipo_type="SME", qib="bad")]
    book = ipos.refresh(tmp_path, NOW, site)
    assert book.problems == [] and "done-ipo" in by_slug(book)


@pytest.mark.parametrize("days, awaited", [(115, True), (116, False)])
def test_a_due_listing_is_awaited_while_a_breakout_can_still_come(days, awaited):
    due = date(2026, 10, 1)
    ipo = ipos.Ipo("x", "X Ltd", "mainboard", "closed", planned_listing=due)
    assert ipos.awaits_listing(ipo, due + timedelta(days=days)) is awaited
