"""Drive the page in a real headless browser against the fake pipeline and save screenshots.

    python -m tests.web.browser_check --screenshots /tmp/shots [--chrome /usr/bin/google-chrome]

Needs the playwright package. Not part of the unit tests.
"""
import argparse
import asyncio
import socket
import subprocess
import sys
import time
from pathlib import Path

from playwright.async_api import async_playwright, expect

ROOT = Path(__file__).resolve().parents[2]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


CODE = "browser-check-code"


async def check_hosted(base, closed, shots, chrome):
    """The page as it behaves on Vercel: with an access code (base) and without one (closed)."""
    problems = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(**({"executable_path": chrome} if chrome else {}))

        async def page_for(address, width=1280, height=800, scheme="light"):
            context = await browser.new_context(viewport={"width": width, "height": height},
                                                color_scheme=scheme, accept_downloads=True)
            page = await context.new_page()
            page.on("pageerror", lambda error: problems.append(f"page error: {error}"))
            page.on("console", lambda m: m.type == "error" and "status of 401" not in m.text
                    and problems.append(f"console: {m.text}"))
            await page.goto(address)
            await expect(page.locator(".node")).to_have_count(10)
            return page

        async def downloaded(page):
            assert (await page.get_attribute("#download-link", "href")).startswith("blob:"), "not from the page"
            async with page.expect_download() as info:
                await page.click("#download-link")
            download = await info.value
            return download.suggested_filename, Path(await download.path()).read_text()

        status = lambda page, node: page.locator(f'.node[data-node="{node}"]')
        requests = []
        page = await page_for(base)
        page.on("request", lambda r: requests.append((r.method, r.url.replace(base, ""))))
        await expect(page.locator("#access-code")).to_be_visible()
        await expect(page.locator("#hosted-note")).to_be_visible()
        await page.screenshot(path=shots / "20-hosted-empty.png")
        await page.fill("#idea", "An app to split grocery bills, and remember it")
        await page.click("#start-button")
        await expect(page.locator("#form-message")).to_contain_text("Enter the access code")
        await page.fill("#access-code", "not-the-right-code")
        await page.click("#start-button")
        await expect(page.locator("#form-message")).to_contain_text("not correct")
        await page.fill("#access-code", CODE)
        await page.click("#start-button")
        await expect(status(page, "user_research")).to_have_attribute("data-status", "running")
        await expect(page.locator("#example-button")).to_be_disabled()
        await expect(status(page, "technical_architect")).to_have_attribute("data-status", "sent", timeout=30000)
        await expect(page.locator("#plan-section")).to_be_visible(timeout=30000)
        await expect(page.locator("#start-button")).to_be_enabled()
        await expect(page.locator("#activity")).to_contain_text("Memory summarised", timeout=10000)
        name, text = await downloaded(page)
        assert name == "plan.md" and "Development plan" in text and "Simulated example" in text, (name, text[:80])
        assert not [u for _, u in requests if "plan.md" in u or u.endswith("/events")], requests
        await page.screenshot(path=shots / "21-hosted-finished.png", full_page=True)
        await page.fill("#idea", "please refuse this idea")
        await page.click("#start-button")
        await expect(page.locator("#outcome-banner")).to_contain_text("refused", timeout=30000)
        await page.fill("#idea", "please fail this run")
        await page.click("#start-button")
        await expect(page.locator("#outcome-banner")).to_contain_text("The run failed", timeout=30000)
        # A connection that ends without any result must not leave the page saying it is running.
        await page.route("**/api/runs/stream", lambda route: route.fulfill(
            status=200, content_type="text/event-stream", body=": started\n\n"))
        await page.click("#start-button")
        await expect(page.locator("#outcome-banner")).to_contain_text("connection ended", timeout=10000)
        await expect(page.locator("#start-button")).to_be_enabled()

        for width, height, scheme, label in ((390, 844, "dark", "22-hosted-phone"), (320, 640, "light", "23-hosted-small")):
            phone = await page_for(base, width, height, scheme)
            extra = await phone.evaluate("document.documentElement.scrollWidth - window.innerWidth")
            if extra > 0:
                problems.append(f"{label}: page scrolls sideways by {extra} pixels")
            await phone.screenshot(path=shots / f"{label}.png")

        page = await page_for(closed)
        await expect(page.locator("#mode-note")).to_contain_text("Live runs are switched off")
        await expect(page.locator("#start-button")).to_be_disabled()
        await expect(page.locator("#idea")).to_be_disabled()
        await expect(page.locator("#access-code")).to_be_hidden()
        await page.screenshot(path=shots / "24-hosted-closed.png")
        await page.click("#example-button")
        await expect(page.locator("#plan-section")).to_be_visible(timeout=40000)
        await expect(page.locator("#start-button")).to_be_disabled()
        name, text = await downloaded(page)
        assert name == "simulated-example-plan.md" and "Simulated example" in text, name
        await browser.close()
    return problems


async def check(base, shots, chrome):
    problems = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(**({"executable_path": chrome} if chrome else {}))

        async def page_for(width, height, scheme, **extra):
            context = await browser.new_context(viewport={"width": width, "height": height},
                                                color_scheme=scheme, accept_downloads=True, **extra)
            page = await context.new_page()
            page.on("pageerror", lambda error: problems.append(f"page error: {error}"))
            page.on("console", lambda m: m.type == "error" and "status of 422" not in m.text and problems.append(f"console: {m.text}"))
            await page.goto(base)
            await expect(page.locator(".node")).to_have_count(10)
            return page

        async def overflow(page, name):
            extra = await page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
            if extra > 0:
                problems.append(f"{name}: page scrolls sideways by {extra} pixels")

        async def shot(page, name, full=True):
            await page.screenshot(path=shots / f"{name}.png", full_page=full)

        status = lambda page, node: page.locator(f'.node[data-node="{node}"]')

        # Laptop, light: empty page, then a live run.
        page = await page_for(1280, 800, "light")
        for hidden in ("#access-code", "#mode-note", "#hosted-note"):  # nothing hosted on your own computer
            await expect(page.locator(hidden)).to_be_hidden()
        await expect(page.locator("#idea-count")).to_have_text("0 of 500 characters")
        await shot(page, "01-laptop-empty")
        await page.fill("#idea", "An app that helps hostel students split shared grocery bills")
        await page.click("#start-button")
        await expect(status(page, "competitor_analysis")).to_have_attribute("data-status", "running")
        await expect(status(page, "user_research")).to_have_attribute("data-status", "running")
        a = await status(page, "user_research").bounding_box()
        b = await status(page, "competitor_analysis").bounding_box()
        assert a["x"] == b["x"] and a["y"] != b["y"], "parallel steps should share a column on a laptop"
        await shot(page, "02-laptop-parallel-running", full=False)
        await expect(page.locator("#simulated-banner")).to_contain_text("Simulated run.")
        await expect(status(page, "technical_architect")).to_have_attribute("data-status", "sent", timeout=30000)
        await shot(page, "03-laptop-sent-back", full=False)
        await page.reload()  # a reload must rejoin the run
        await expect(status(page, "user_experience")).to_have_attribute("data-status", "reused", timeout=30000)
        await expect(page.locator("#plan-section")).to_be_visible(timeout=30000)
        await shot(page, "04-laptop-finished")
        await status(page, "user_research").click()
        await expect(page.locator("#output")).to_contain_text("Assumption")
        await expect(page.locator("#output a.chip.source")).to_have_count(1)
        await page.locator(".work").screenshot(path=shots / "05-laptop-research-output.png")
        await status(page, "technical_architect").click()
        await expect(page.locator(".attempts button")).to_have_count(2)
        await page.locator(".work").screenshot(path=shots / "06-laptop-architect-output.png")
        await page.locator("#plan-section").screenshot(path=shots / "07-laptop-plan.png")
        shapes = await page.evaluate("""() => {
            const box = document.createElement('div');
            box.append(window.Render.markdown('- A claim _(assumption)_ with snake_case_name <https://example.org/a_b_c>\\n  > The excerpt.\\n\\n<javascript:alert(1)>'));
            return [box.querySelector('em')?.textContent, box.querySelector('a')?.getAttribute('href'),
                    box.querySelector('li blockquote')?.textContent, box.querySelectorAll('a').length, box.textContent.includes('snake_case_name')];
        }""")
        assert shapes == ["(assumption)", "https://example.org/a_b_c", "The excerpt.", 1, True], shapes
        async with page.expect_download() as info:
            await page.click("#download-link")
        download = await info.value
        text = Path(await download.path()).read_text()
        assert "Development plan" in text and "Simulated example" in text, "download content"

        # Nothing hostile may have run or become an element or link.
        assert await page.evaluate("window.__pwned") is None, "injected script ran"
        assert await page.locator("main img, main script").count() == 0, "markup was parsed"
        links = await page.eval_on_selector_all("main a", "els => els.map(a => [a.getAttribute('href'), a.rel])")
        for href, rel in links:
            if not href.startswith("/api/"):
                assert href.startswith(("http://", "https://")) and "noopener" in rel, (href, rel)
        await overflow(page, "laptop")

        # Refused and failed runs.
        for idea, title, name in (("please refuse this idea", "This idea was refused.", "08-refused"),
                                  ("please fail this run", "The run failed.", "09-failed")):
            await page.fill("#idea", idea)
            await page.click("#start-button")
            await expect(page.locator("#outcome-banner")).to_contain_text(title, timeout=30000)
            await expect(page.locator("#plan-section")).to_be_hidden()
            await shot(page, name, full=False)
        await page.fill("#idea", "x" * 501)
        await page.click("#start-button")
        await expect(page.locator("#form-message")).to_contain_text("too long")

        # Phone, dark: the example replay.
        phone = await page_for(390, 844, "dark", device_scale_factor=2, has_touch=True)
        await shot(phone, "10-phone-empty")
        await phone.click("#example-button")
        await expect(phone.locator("#simulated-banner")).to_be_visible()
        await expect(status(phone, "competitor_analysis")).to_have_attribute("data-status", "running", timeout=30000)
        a = await status(phone, "user_research").bounding_box()
        b = await status(phone, "competitor_analysis").bounding_box()
        assert abs(a["y"] - b["y"]) < 2 and b["x"] > a["x"] + a["width"] - 1, "parallel steps side by side on a phone"
        await expect(status(phone, "technical_architect")).to_have_attribute("data-status", "sent", timeout=30000)
        await phone.locator(".drawing").screenshot(path=shots / "11-phone-sent-back.png")
        await expect(phone.locator("#plan-section")).to_be_visible(timeout=30000)
        await shot(phone, "12-phone-finished")
        await overflow(phone, "phone")

        # Other widths and schemes.
        for width, height, scheme, name in ((1280, 800, "dark", "13-laptop-dark"), (1180, 700, "light", "14-narrow-laptop"),
                                            (1024, 700, "light", "16-below-breakpoint"),
                                            (320, 640, "light", "15-small-phone")):
            other = await page_for(width, height, scheme)
            await other.click("#example-button")
            await expect(other.locator("#plan-section")).to_be_visible(timeout=40000)
            await overflow(other, name)
            await other.locator(".drawing").screenshot(path=shots / f"{name}.png")
        for width in (1180, 1280, 1440, 390, 320):
            sized = await page_for(width, 800, "light")
            await sized.click("#example-button")
            await expect(sized.locator("#plan-section")).to_be_visible(timeout=40000)
            bad = await sized.evaluate("""() => {
                const box = e => e.getBoundingClientRect();
                const hit = (a, b) => a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 1 && b.top < a.bottom - 1;
                const nodes = [...document.querySelectorAll('.node')];
                const texts = [...document.querySelectorAll('.together, .return-label')];
                const found = texts.filter(t => nodes.some(n => hit(box(t), box(n)))).map(t => 'overlaps: ' + t.textContent);
                return found.concat(nodes.filter(n => n.scrollWidth > n.clientWidth).map(n => 'overflows: ' + n.dataset.node));
            }""")
            problems.extend(f"width {width}: {item}" for item in bad)
        await browser.close()
    return problems


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshots", type=Path, required=True)
    parser.add_argument("--chrome", default="")
    args = parser.parse_args()
    args.screenshots.mkdir(parents=True, exist_ok=True)
    servers = []

    def serve(*extra):
        port = free_port()
        servers.append(subprocess.Popen(
            [sys.executable, "-m", "tests.web.fake_server", "--port", str(port), "--delay", "0.5", *extra], cwd=ROOT))
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), 0.1).close()
                break
            except OSError:
                time.sleep(0.1)
        return f"http://127.0.0.1:{port}"

    try:
        problems = asyncio.run(check(serve(), args.screenshots, args.chrome))
        problems += asyncio.run(check_hosted(serve("--hosted", "--access-code", CODE), serve("--hosted", "--access-code", "short"),
                                             args.screenshots, args.chrome))
    finally:
        for server in servers:
            server.terminate()
            server.wait(timeout=10)
    print("\n".join(problems) or "Browser check passed with no page or console errors.")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
