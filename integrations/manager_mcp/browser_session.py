"""One isolated Chromium context per local MCP process."""

from contextlib import asynccontextmanager
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from playwright.async_api import Error as BrowserError, async_playwright


class BrowserSession:
    def __init__(self, context, url):
        self.origin = str(url).rstrip("/")
        self.context = context

    async def login(self, username, password):
        page = await self.context.new_page()
        page.set_default_timeout(20000)
        login_url = self.origin + "/login"

        async def same_site(route):
            req = route.request
            if not req.url.startswith(self.origin + "/") or (req.method != "GET" and req.url != login_url):
                await route.abort()
            elif req.is_navigation_request() and urlsplit(req.url).path != "/login":
                # A successful login navigates away. Avoid loading the entire dashboard.
                await route.fulfill(status=200, content_type="text/html", body="<title>Manager</title>")
            else:
                await route.continue_()

        try:
            await page.route("**/*", same_site)
            response = await page.goto(login_url + "?portal=internal", wait_until="domcontentloaded")
            if not response or not response.ok or page.url.partition("?")[0] != login_url:
                raise RuntimeError("无法打开管理系统内部登录页，请检查 XTYF_URL")
            form = page.locator('#login-wrap[data-portal="internal"] #login-form')
            await form.locator('[name="username"]').fill(username)
            await form.locator('[name="password"]').fill(password)
            async with page.expect_response(lambda r: r.url == login_url and r.request.method == "POST") as pending:
                await form.locator("#login-submit-btn").click()
            reply = await pending.value
            # The page navigates as soon as it parses the response. The subsequent
            # bootstrap verifies the internal account via the same cookie jar.
            if not reply.ok:
                raise RuntimeError(f"HTTP {reply.status} 内部账号登录失败，请检查账号、密码和登录限制")
        except (BrowserError, ValueError, AttributeError):
            raise RuntimeError("无头浏览器登录失败，请检查管理系统地址和登录页") from None
        finally:
            await page.close()

    async def request(self, method, path, headers, *, json=None, data=None):
        # Playwright's request context shares only this browser context's cookies.
        try:
            response = await self.context.request.fetch(
                self.origin + path,
                method=method,
                headers=headers,
                data=json,
                form=data,
                max_redirects=0,
                max_retries=0,
                timeout=20000,
            )
            try:
                # Playwright already decoded the body. Forward only application headers
                # so httpx cannot decompress a reverse proxy's gzip response twice.
                headers = {
                    key: value
                    for key, value in response.headers.items()
                    if key.lower() in {"x-csrf-token", "x-invoice-snapshot-state", "x-invoice-snapshot-updated-at"}
                }
                return httpx.Response(response.status, headers=headers, content=await response.body())
            finally:
                await response.dispose()
        except BrowserError:
            raise httpx.TransportError("管理系统请求失败") from None


@asynccontextmanager
async def headless_session(url, profile_root=None, member_id=None):
    if profile_root and not member_id:
        raise ValueError("复用登录状态必须设置 XTYF_MEMBER_ID")
    async with async_playwright() as playwright:
        if profile_root:
            site = sha256(str(url).encode()).hexdigest()[:24]
            profile = Path(profile_root).expanduser()
            if not profile.is_absolute():
                raise ValueError("XTYF_PROFILE_ROOT 必须为个人私有目录的绝对路径")
            directory = profile / f"manager-{site}-{member_id}"
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            context = await playwright.chromium.launch_persistent_context(
                directory, headless=True, service_workers="block"
            )
            try:
                yield BrowserSession(context, url)
            finally:
                await context.close()
            return
        browser = await playwright.chromium.launch(headless=True)
        try:
            context = await browser.new_context(service_workers="block")
            yield BrowserSession(context, url)
        finally:
            await browser.close()
