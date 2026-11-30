// Real application routes with fictional, intercepted auth/API responses only.
// Start Vite on 5217 with dummy auth/API URLs matching ASK_CARE_TEST_URL.
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const http = require("node:http");
const base = process.env.ASK_CARE_TEST_URL || "http://127.0.0.1:5217";
const output = process.env.ASK_CARE_SCREENSHOT_DIR;
const user = {
  id: "00000000-0000-4000-8000-000000000001",
  email: "owner@example.test",
  email_confirmed_at: "2026-01-01",
  aud: "authenticated",
  app_metadata: {},
  user_metadata: {
    first_name: "Alex",
    last_name: "Demo",
    role: "owner",
    org_id: "00000000-0000-4000-8000-000000000002",
  },
};

async function run() {
  let finishStream;
  const streamServer = http.createServer((request, response) => {
    response.setHeader("Access-Control-Allow-Origin", base);
    response.setHeader("Access-Control-Allow-Headers", "authorization, content-type, accept");
    response.setHeader("Access-Control-Allow-Methods", "POST, OPTIONS");
    if (request.method === "OPTIONS") return response.writeHead(204).end();
    response.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-store" });
    response.write('data: {"type":"status","stage":"responding"}\n\n');
    response.write('data: {"type":"delta","text":"First streamed sentence. "}\n\n');
    finishStream = () => response.end('data: {"type":"delta","text":"Second sentence."}\n\ndata: {"type":"done"}\n\n');
  });
  await new Promise((resolve) => streamServer.listen(0, "127.0.0.1", resolve));
  const browser = await chromium.launch({
    channel: process.env.BROWSER_CHANNEL || "msedge",
    headless: true,
  });
  try {
    const context = await browser.newContext({
      viewport: { width: 1440, height: 1000 },
    });
    const page = await context.newPage();
    page.setDefaultTimeout(12000);
    const errors = [],
      unexpected = [],
      writes = [],
      aiRequests = [];
    let failFeed = false,
      withItems = false;
    let chatMode = "success",
      finishReply;
    const reply =
      "Scheduled visits for tomorrow:\n• 09:00 — Fictional Client with Demo Worker.\n<img src=x onerror=alert(1)>";
    page.on("pageerror", (error) => errors.push(error.message));
    await context.addInitScript(
      ({ user, host }) => {
        localStorage.setItem(
          `sb-${host.split(".")[0]}-auth-token`,
          JSON.stringify({
            user,
            access_token: `e30.${btoa(JSON.stringify({ sub: user.id, exp: 2100000000, aud: "authenticated" }))}.test`,
            refresh_token: "fixture",
            expires_at: 2100000000,
            expires_in: 3600,
            token_type: "bearer",
          }),
        );
      },
      { user, host: new URL(base).hostname },
    );
    await context.route("**/auth/v1/**", (r) => r.fulfill({ json: user }));
    await context.route("**/api/**", async (r) => {
      if (r.request().method() === "OPTIONS") return r.continue();
      const p = new URL(r.request().url()).pathname;
      if (p === "/api/ai/chat") {
        aiRequests.push(r.request().postDataJSON());
        assert.match(r.request().headers().authorization, /^Bearer /);
        assert.equal(r.request().method(), "POST");
        assert.equal(r.request().headers().accept, "text/event-stream");
        if (chatMode === "refresh") {
          chatMode = "success";
          return r.fulfill({ status: 401, json: { error: { code: "UNAUTHORIZED", message: "Expired" } } });
        }
        if (chatMode === "streaming")
          return r.continue({ url: `http://127.0.0.1:${streamServer.address().port}/api/ai/chat` });
        if (chatMode === "held")
          await new Promise((resolve) => {
            finishReply = resolve;
          });
        if (chatMode === "timeout")
          return r.fulfill({
            status: 504,
            json: { error: { code: "AI_TIMEOUT", message: "Timeout" } },
          });
        if (chatMode === "malformed")
          return r.fulfill({ json: { reply: null } });
        return r.fulfill({ contentType: "text/event-stream", body:
          `data: ${JSON.stringify({type: "delta", text: reply})}\n\ndata: {"type":"done"}\n\n` });
      }
      if (r.request().method() !== "GET") writes.push(p);
      let data;
      if (p === "/api/billing/status")
        data = {
          has_access: true,
          subscription_status: "active",
          new_billing_flow: true,
          billing_timezone: "America/St_Johns",
        };
      else if (p === "/api/attention-items") {
        if (failFeed)
          return r.fulfill({
            status: 503,
            json: { error: { message: "Unavailable" } },
          });
        data = {
          org_id: user.user_metadata.org_id,
          checked_at: new Date().toISOString(),
          items: withItems
            ? [
                {
                  id: "care:fixture",
                  category: "coverage",
                  stage: "cover_slots",
                  urgency: "urgent",
                  subject: "Fictional care request",
                  detail: "One care slot needs coverage",
                  due_on: null,
                  target: { kind: "placement", record_id: "fixture" },
                },
              ]
            : [],
          unread_count: 0,
        };
      } else if (p === "/api/activity")
        data = {
          today: "2026-11-10",
          timezone: "America/St_Johns",
          entries: withItems
            ? [
                {
                  id: "event:fixture",
                  kind: "completed",
                  category: "coverage",
                  title: "Fixture coverage updated",
                  created_at: "2026-11-10T12:00:00Z",
                  actor: "Alex Demo",
                  mine: true,
                  unread: false,
                  target: null,
                },
              ]
            : [],
          next_cursor: null,
        };
      else if (p === "/api/notifications")
        data = { notifications: [], unread_count: 0 };
      else if (["/api/clients", "/api/org-members", "/api/shifts"].includes(p))
        data = [];
      else {
        unexpected.push(p);
        data = [];
      }
      return r.fulfill({ json: data });
    });
    const dock = () =>
      page.getByRole("complementary", { name: "Action Tower", exact: true });
    const floating = () =>
      page.getByRole("dialog", { name: "Action Tower", exact: true });
    const launcher = () =>
      page.getByRole("button", { name: /^Open Action Tower/ });
    const question = () =>
      page.getByRole("textbox", { name: "Your question for Care Harbor" });
    const shot = async (name) => {
      if (output) {
        fs.mkdirSync(output, { recursive: true });
        await page.screenshot({
          path: path.join(output, `${name}.png`),
          animations: "disabled",
        });
      }
    };
    const noPageOverflow = async () =>
      assert.equal(
        await page.evaluate(
          () => document.documentElement.scrollWidth > innerWidth,
        ),
        false,
      );

    await page.goto(`${base}/dashboard`);
    const embedded = page.getByRole("region", {
      name: "Needs attention",
      exact: true,
    });
    await embedded.getByRole("tab", { name: "Ask Care Harbor" }).waitFor();
    assert.equal(await launcher().count(), 0);
    const fullMain = await page.locator("main").boundingBox();
    const sidebar = await page.locator("aside").boundingBox();
    await embedded
      .getByRole("tab", { name: "Your Work", exact: false })
      .focus();
    await page.keyboard.press("End");
    await dock().waitFor();
    assert.equal(
      await dock()
        .getByRole("tab", { name: "Ask Care Harbor" })
        .evaluate((el) => el === document.activeElement),
      true,
    );
    const panelBox = await dock().boundingBox(),
      resizedMain = await page.locator("main").boundingBox();
    assert.ok(panelBox.width >= 400 && panelBox.width <= 480);
    assert.equal(panelBox.height, 1000);
    assert.ok(
      resizedMain.x + resizedMain.width <= panelBox.x + 1,
      "Panel must not overlay the page",
    );
    assert.ok(fullMain.width - resizedMain.width >= 400);
    assert.deepEqual(
      await page.locator("aside").boundingBox(),
      sidebar,
      "Left navigation stays unchanged",
    );
    assert.equal(
      await page
        .locator(".dashboard-work-grid")
        .evaluate(
          (el) => getComputedStyle(el).gridTemplateColumns.split(" ").length,
        ),
      1,
    );
    await dock()
      .getByRole("button", { name: /What visits are scheduled for tomorrow/ })
      .click();
    assert.equal(
      await question().inputValue(),
      "What visits are scheduled for tomorrow?",
    );
    assert.equal(
      await question().evaluate((el) => el === document.activeElement),
      true,
    );
    assert.equal(
      await dock()
        .getByRole("button", { name: "Send question", exact: true })
        .isDisabled(),
      false,
    );
    await question().fill("My question\nwith a second line");
    await question().press("Shift+Enter");
    assert.ok((await question().inputValue()).includes("\n"));
    await shot("ask-care-desktop");
    await dock().getByRole("tab", { name: "Recent Activity" }).click();
    await floating().waitFor();
    assert.equal(
      await page
        .locator("main")
        .evaluate((el) => el.getBoundingClientRect().width),
      fullMain.width,
    );
    assert.equal(
      await floating()
        .getByRole("tab", { name: "Recent Activity" })
        .getAttribute("aria-selected"),
      "true",
    );
    assert.equal(
      await floating()
        .getByRole("tab", { name: "Recent Activity" })
        .evaluate((el) => el === document.activeElement),
      true,
    );
    await floating()
      .getByRole("tab", { name: /Your Work/ })
      .click();
    await floating().getByText("No actions in the current checks").waitFor();
    await floating().getByRole("tab", { name: "Ask Care Harbor" }).click();
    assert.ok((await question().inputValue()).startsWith("My question"));
    await page.keyboard.press("Escape");
    await dock().waitFor({ state: "hidden" });
    assert.equal(
      await embedded
        .getByRole("tab", { name: "Ask Care Harbor" })
        .evaluate((el) => el === document.activeElement),
      true,
    );
    await embedded.getByRole("tab", { name: "Ask Care Harbor" }).click();
    assert.ok((await question().inputValue()).startsWith("My question"));

    // Route changes close the panel; reopening retains only this session's draft.
    await page.getByRole("link", { name: "Clients", exact: true }).click();
    await page.waitForURL("**/dashboard/clients");
    await launcher().click();
    await dock().waitFor();
    await dock()
      .getByRole("button", { name: "Minimize Action Tower", exact: true })
      .click();
    assert.equal(
      await launcher().evaluate((el) => el === document.activeElement),
      true,
    );
    await launcher().click();
    await dock()
      .getByRole("tab", { name: /Your Work/ })
      .click();
    await floating().waitFor();
    await shot("ask-care-floating");
    await floating().getByRole("tab", { name: "Ask Care Harbor" }).click();

    for (const width of [1200, 1024, 768, 390, 320]) {
      await page.setViewportSize({ width, height: 844 });
      const box = await dock().boundingBox();
      assert.ok(box.x >= 0 && box.x + box.width <= width + 1);
      if (width < 1200) {
        const main = await page.locator(".attention-page").boundingBox();
        assert.ok(
          main.y >= box.y + box.height - 1,
          "Narrow layout stacks; it never overlays the page",
        );
      }
      await noPageOverflow();
      await question().fill(`Draft at ${width}px`);
      if (width === 390) await shot("ask-care-mobile");
    }
    await page.setViewportSize({ width: 390, height: 500 });
    const smallBox = await dock().boundingBox();
    const composerBox = await question().boundingBox();
    assert.ok(
      composerBox.y + composerBox.height <= smallBox.y + smallBox.height,
    );
    await page.keyboard.press("Escape");
    assert.equal(
      await launcher().evaluate((el) => el === document.activeElement),
      true,
    );
    await launcher().click();
    await dock()
      .getByRole("tab", { name: /Your Work/ })
      .click();
    await page.getByRole("button", { name: "Open menu", exact: true }).click();
    await floating().waitFor({ state: "hidden" });
    await page.getByRole("button", { name: "Close menu", exact: true }).click();
    await floating().waitFor();

    // An unavailable work feed does not disable the independent assistant.
    failFeed = true;
    await page.reload();
    await launcher().click();
    await floating().getByRole("tab", { name: "Ask Care Harbor" }).click();
    await dock().waitFor();
    assert.equal(
      await question().inputValue(),
      "",
      "Reload clears the in-memory draft",
    );
    failFeed = false;
    withItems = true;
    await page.reload();
    await launcher().click();
    await floating()
      .getByText("Fictional care request", { exact: true })
      .waitFor();
    await floating()
      .getByRole("button", { name: "History", exact: true })
      .click();
    await floating()
      .getByText("Fixture coverage updated", { exact: true })
      .waitFor();
    await floating().getByRole("tab", { name: "Ask Care Harbor" }).click();
    await dock()
      .getByRole("tab", { name: /Your Work/ })
      .click();
    await floating()
      .getByText("Fictional care request", { exact: true })
      .waitFor();
    await floating().getByRole("tab", { name: "Recent Activity" }).click();
    await floating()
      .getByText("Fixture coverage updated", { exact: true })
      .waitFor();
    assert.deepEqual(
      aiRequests,
      [],
      "Drafting and tab changes must not send questions",
    );
    await floating().getByRole("tab", { name: "Ask Care Harbor" }).click();
    await page.setViewportSize({ width: 1440, height: 1000 });
    await question().fill("  What visits are scheduled for tomorrow?  ");
    chatMode = "held";
    await question().press("Enter");
    await dock().getByRole("status").waitFor();
    assert.equal(await question().getAttribute("readonly"), "");
    assert.equal(
      await dock()
        .getByRole("button", { name: "Sending question" })
        .isDisabled(),
      true,
    );
    await question().press("Enter");
    await dock()
      .getByRole("tab", { name: /Your Work/ })
      .click();
    await floating().getByRole("tab", { name: "Ask Care Harbor" }).click();
    await dock().getByRole("status").waitFor();
    assert.equal(
      aiRequests.length,
      1,
      "Only one in-flight request across tab changes",
    );
    assert.deepEqual(aiRequests[0], {
      message: "What visits are scheduled for tomorrow?",
    });
    while (!finishReply)
      await new Promise((resolve) => setTimeout(resolve, 10));
    finishReply();
    await dock().locator(".ask-care-reply").waitFor();
    assert.equal(
      await dock().locator(".ask-care-reply > p:last-child").textContent(),
      reply,
    );
    assert.equal(
      await dock().locator("img").count(),
      0,
      "Model text is not interpreted as HTML",
    );
    assert.equal(await question().inputValue(), "");
    await shot("ask-care-live-chat");
    await page.setViewportSize({ width: 390, height: 844 });
    await noPageOverflow();
    await shot("ask-care-live-chat-mobile");
    chatMode = "timeout";
    await question().fill("Which workers have scheduled visits today?");
    await dock()
      .getByRole("button", { name: "Send question", exact: true })
      .click();
    await dock().getByRole("alert").waitFor();
    assert.match(await dock().getByRole("alert").textContent(), /too long/);
    assert.equal(
      await question().inputValue(),
      "Which workers have scheduled visits today?",
    );
    assert.equal(aiRequests.length, 2);
    chatMode = "success";
    await dock()
      .getByRole("button", { name: "Retry question", exact: true })
      .click();
    await page.waitForFunction(
      () => document.querySelectorAll(".ask-care-reply").length === 2,
    );
    assert.equal(aiRequests.length, 3);
    await context.setOffline(true);
    await question().fill("This week?");
    await question().press("Enter");
    await dock().getByRole("alert").waitFor();
    assert.match(await dock().getByRole("alert").textContent(), /offline/);
    await context.setOffline(false);
    assert.equal(
      aiRequests.length,
      3,
      "Reconnection does not send a queued question",
    );
    chatMode = "malformed";
    await dock()
      .getByRole("button", { name: "Retry question", exact: true })
      .click();
    await page.waitForFunction(() =>
      document
        .querySelector(".ask-care-error")
        ?.textContent.includes("Could not get a reply"),
    );
    assert.equal(await question().inputValue(), "This week?");
    assert.equal(await dock().locator(".ask-care-reply").count(), 2);
    chatMode = "streaming";
    await dock().getByRole("button", { name: "Retry question", exact: true }).click();
    await dock().getByText("First streamed sentence.", { exact: false }).waitFor();
    assert.equal(await question().evaluate((el) => el.readOnly), true);
    assert.equal(await dock().getByText("Second sentence.", { exact: false }).count(), 0);
    await shot("ask-care-streaming-partial");
    assert.ok(finishStream, "HTTP response remains open after the first visible text");
    finishStream();
    await dock().getByText("First streamed sentence. Second sentence.", { exact: true }).waitFor();
    await page.waitForFunction(() => !document.querySelector('.ask-care-composer textarea').readOnly);
    assert.equal(await dock().locator(".ask-care-reply").count(), 3);
    chatMode = "refresh";
    const beforeRefresh = aiRequests.length;
    await question().fill("Hello again");
    await question().press("Enter");
    await page.waitForFunction(() => document.querySelectorAll('.ask-care-reply').length === 4);
    assert.equal(aiRequests.length, beforeRefresh + 2, "401 retries once before streaming starts");
    await page.reload();
    await launcher().click();
    await floating().getByRole("tab", { name: "Ask Care Harbor" }).click();
    assert.equal(await dock().locator(".ask-care-reply").count(), 0);
    assert.deepEqual(writes, [], "Chat must not write agency records");
    assert.deepEqual(unexpected, []);
    assert.deepEqual(errors, []);
    console.log(
      "PASS: responsive layout, keyboard/focus, real API contract/auth, loading, duplicate protection, replies, safe text, explicit retry, offline recovery, malformed responses and session-only history.",
    );
  } finally {
    await browser.close();
    streamServer.closeAllConnections();
    await new Promise((resolve) => streamServer.close(resolve));
  }
}
run().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
