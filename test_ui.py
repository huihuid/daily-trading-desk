from contextlib import contextmanager
import os
from pathlib import Path
from threading import Thread
import unittest

from app import DeskServer

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None


@unittest.skipUnless(sync_playwright, "Install Playwright to run the browser checks.")
class BrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        playwright = sync_playwright().start()
        cls.addClassCleanup(playwright.stop)
        endpoint = os.getenv("DESK_TEST_CDP")
        if endpoint:
            cls.browser = playwright.chromium.connect_over_cdp(endpoint)
        elif Path(playwright.chromium.executable_path).is_file():
            cls.browser = playwright.chromium.launch(channel="chromium")
        else:
            raise unittest.SkipTest("Install Chromium with python3 -m playwright install chromium.")
        cls.addClassCleanup(cls.browser.close)
        server = DeskServer(("127.0.0.1", 0), demo=True)
        cls.url = f"http://127.0.0.1:{server.server_port}"
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)

    @contextmanager
    def report(self, width, is_mobile=True):
        with self.browser.new_context(viewport={"width": width, "height": 844},
                                      is_mobile=is_mobile, has_touch=is_mobile,
                                      reduced_motion="reduce") as context:
            page = context.new_page()
            page.goto(self.url)
            expect(page.get_by_role("table")).to_be_visible()
            yield page

    def test_watchlist_readable_without_horizontal_scrolling(self):
        for width, mobile in ((320, True), (320, False), (390, True), (768, True), (1200, False)):
            with self.subTest(width=width, mobile=mobile), self.report(width, mobile) as page:
                table = page.get_by_role("table", name="Find the leaders")
                row = table.get_by_role("row").nth(1)
                cells = row.get_by_role("cell")
                expect(cells).to_have_count(5)
                expect(table.get_by_role("columnheader")).to_have_count(5)
                self.assertTrue(page.evaluate(
                    "document.documentElement.scrollWidth === document.documentElement.clientWidth"
                ))
                self.assertTrue(all(0 <= box["x"] and box["x"] + box["width"] <= width
                                    for box in (cell.bounding_box() for cell in cells.all())))
                if width <= 790:
                    expect(row.get_by_text("Reference / stop")).to_be_visible()
                    expect(row.get_by_text("Target / reward to risk")).to_be_visible()
                    expect(page.get_by_role("link", name="Watchlist")).to_be_visible()
                else:
                    expect(row.get_by_text("Reference / stop")).to_be_hidden()
                if width == 320:
                    date = page.locator("#date")
                    expect(date).to_be_enabled()
                    date.select_option(index=1)
                    expect(page.locator("#report")).to_be_visible()
                    expect(page.locator("#next")).to_be_enabled()
                    closed_width, intrinsic_width = date.evaluate("""select => {
                        const uncompressed = select.cloneNode(true);
                        uncompressed.removeAttribute("id");
                        Object.assign(uncompressed.style, {
                            position: "absolute", visibility: "hidden", width: "max-content",
                            minWidth: "0", maxWidth: "none"
                        });
                        select.after(uncompressed);
                        const widths = [select.offsetWidth, uncompressed.offsetWidth];
                        uncompressed.remove();
                        return widths;
                    }""")
                    self.assertGreaterEqual(closed_width, intrinsic_width)
                    shell = page.locator(".hero").bounding_box()
                    for button in page.locator(".date-control button").all():
                        box = button.bounding_box()
                        self.assertGreaterEqual(box["width"], 44)
                        self.assertGreaterEqual(box["height"], 44)
                        self.assertGreaterEqual(box["x"], shell["x"])
                        self.assertLessEqual(box["x"] + box["width"], shell["x"] + shell["width"])
                    self.assertTrue(page.evaluate(
                        "document.documentElement.scrollWidth === document.documentElement.clientWidth"
                    ))

    def test_keyboard_navigation_and_focus(self):
        with self.report(390) as page:
            press = page.keyboard.press
            press("Tab")
            expect(page.get_by_text("Skip to report")).to_be_focused()
            press("Enter")
            expect(page.locator("#top")).to_be_focused()
            press("Tab")
            expect(page.locator("#previous")).to_be_focused()
            press("Space")
            expect(page.locator("#next")).to_be_enabled()
            expect(page.locator("#report")).to_be_visible()
            press("Tab")
            press("Tab")
            expect(page.locator("#next")).to_be_focused()
            press("Enter")
            expect(page.locator("#date")).to_be_focused()
            expect(page.locator("#report")).to_be_visible()

        with self.report(390) as page:
            press = page.keyboard.press
            for _ in range(5):
                press("Tab")
            expect(page.get_by_role("link", name="Watchlist")).to_be_focused()
            press("Enter")
            expect(page.locator("#watchlist")).to_be_focused()
            press("Tab")
            expect(page.locator(".status-key a")).to_be_focused()
            press("Tab")
            expect(page.locator("#watch a").first).to_be_focused()
            rule = page.locator("#watch a").first.get_attribute("href")
            press("Enter")
            expect(page.locator(rule)).to_be_focused()
            expect(page.locator(rule)).to_have_css("outline-style", "solid")
            expect(page.locator(rule + " + .playbook-body")).to_be_visible()
            press("Space")
            expect(page.locator(rule + " + .playbook-body")).to_be_hidden()
            press("Tab")
            expect(page.locator("#rulesList details").nth(1).locator("summary")).to_be_focused()

    def test_portfolio_keyboard_does_not_lose_focus(self):
        with self.report(390) as page:
            press = page.keyboard.press
            for _ in range(3):
                press("Tab")
            expect(page.locator("#edit")).to_be_focused()
            press("Enter")
            expect(page.get_by_role("dialog", name="Portfolio settings")).to_be_visible()
            expect(page.locator("#close")).to_be_focused()
            for _ in range(6):
                press("Tab")
            expect(page.locator("#add")).to_be_focused()
            press("Space")
            holding = page.locator(".holding").last
            expect(holding.get_by_role("combobox", name="Ticker")).to_be_focused()
            remove = holding.get_by_role("button", name="Remove holding")
            for _ in range(12):
                press("Tab")
                self.assertTrue(holding.evaluate("row => row.contains(document.activeElement)"))
                if remove.evaluate("button => button === document.activeElement"):
                    break
            expect(remove).to_be_focused()
            press("Space")
            expect(page.locator("#add")).to_be_focused()
            press("Escape")
            expect(page.locator("#edit")).to_be_focused()
