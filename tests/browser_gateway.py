"""Browser checks with an in-memory gateway. All traffic is intercepted by Playwright."""

import json
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

ASSETS = Path(__file__).resolve().parents[1] / "deploy" / "gateway-web"
ORIGIN = "https://gateway.invalid"
TASK = str(uuid.uuid4())


def check(browser):
    context = browser.new_context(locale="zh-CN")
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(error.name))
    submissions = []
    polls = []
    receipts = []

    def serve(route):
        request = route.request
        url = urlsplit(request.url)
        assert url.netloc == "gateway.invalid"
        path = url.path
        if path == "/" or path.startswith("/web/"):
            name = "index.html" if path == "/" else path.split("/")[-1]
            assert "authorization" not in request.headers
            return route.fulfill(path=ASSETS / name)
        if request.headers.get("authorization") != "Bearer test-only":
            return route.fulfill(status=401, json={})
        if path == "/ready":
            return route.fulfill(json={"status": "ready"})
        if request.method == "POST":
            submissions.append((url, request.headers["idempotency-key"], request.post_data_buffer))
            if path == "/mineru/task":
                return route.abort()
            if path == "/two_stage/task":
                return route.fulfill(status=403, json={})
            if len(submissions) == 3:
                return route.fulfill(status=503, json={})
            return route.fulfill(json={"task_id": TASK})
        if path.startswith("/receipts/"):
            receipts.append(request.headers["idempotency-key"])
            if path == "/receipts/images":
                return route.fulfill(status=404, json={})
            return route.fulfill(json={"task_id": TASK})
        if path == f"/tasks/{TASK}/status":
            polls.append(path)
            return route.fulfill(json={
                "task_id": TASK, "state": "STARTED" if len(polls) == 1 else "SUCCESS",
                "stage": "vision", "progress": {"images_total": 3, "images_completed": 2},
            })
        if path == f"/tasks/{TASK}/result":
            return route.fulfill(json={"result": [{"text": "sample"}]})
        return route.fulfill(status=404, json={})

    context.route("**/*", serve)
    page.goto(ORIGIN)
    page.set_default_timeout(6000)
    expect(page.locator("#tier")).to_have_value("advanced")
    expect(page.locator("input:checked")).to_have_value("normal")
    page.click("#start")
    expect(page.locator("#warning")).to_be_visible()
    page.set_input_files("#file", {"name": "a.txt", "mimeType": "text/plain", "buffer": b"abc"})
    expect(page.locator("#warning")).to_contain_text("不支持")
    page.evaluate("""() => {
        const data = new DataTransfer()
        data.items.add(new File(['test'], '<img onerror=alert(1)>.pdf'))
        document.querySelector('#drop').dispatchEvent(new DragEvent('drop', {dataTransfer: data}))
    }""")
    page.click("#start")
    page.fill("#token", "wrong")
    page.click("#verify")
    expect(page.locator("#authError")).to_contain_text("无效")
    assert not submissions
    page.fill("#token", "test-only")
    page.click("#verify")
    expect(page.locator(".job .detail")).to_have_text("图片 2 / 3")
    assert submissions[0][1] == receipts[0] and len(submissions) == 1
    assert submissions[0][0].query == "chunk_type=true&return_txt=false"
    assert b"advanced" in submissions[0][2] and b"normal" in submissions[0][2]
    assert page.locator(".job img").count() == 0
    expect(page.locator("#token")).to_have_value("")
    with page.expect_download() as download:
        page.get_by_text("下载 JSON").click()
    assert json.loads(download.value.path().read_bytes())["result"][0]["text"] == "sample"

    page.set_viewport_size({"width": 360, "height": 800})
    for mode in ("two-stage", "images"):
        page.select_option("#mode", mode)
        page.check('input[value="urgent"]')
        page.set_input_files("#file", {"name": "a.pdf", "mimeType": "application/pdf", "buffer": b"x"})
        page.click("#start")
        if mode == "two-stage":
            expect(page.locator(".job").first).to_contain_text("未获准")
            assert not submissions[1][0].query
            assert all(word in submissions[1][2] for word in (b"urgent", b"chunk_type", b"return_txt"))
        else:
            page.get_by_role("button", name="原键重试").click()
            expect(page.locator(".job").first).to_contain_text("解析完成")
            assert receipts[1] == submissions[2][1] == submissions[3][1]
    assert len(set(item[1] for item in submissions)) == 3
    assert page.evaluate("document.body.scrollWidth <= innerWidth")
    page.click("#lookup")
    page.fill("#taskId", "bad")
    page.click("#queryForm .primary")
    expect(page.locator("#queryError")).to_contain_text("UUID")
    page.fill("#taskId", str(uuid.uuid4()))
    page.click("#queryForm .primary")
    expect(page.locator(".job").first).to_contain_text("未找到任务")
    page.click("#docsLink")
    expect(page.locator("#example")).to_contain_text(ORIGIN)
    assert page.evaluate("document.body.scrollWidth <= innerWidth")
    assert "test-only" not in page.content()
    assert page.evaluate("!localStorage.length && !sessionStorage.length && !document.cookie")
    page.click("#access")
    page.click("#logout")
    page.click("#workLink")
    expect(page.locator("#empty")).to_be_visible()
    assert not errors
    context.close()


if __name__ == "__main__":
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch()
        check(chromium)
        chromium.close()
        print("Gateway workspace browser checks passed")
