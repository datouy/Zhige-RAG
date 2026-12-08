const { test, expect } = require("@playwright/test");

test("loads the workspace and exposes runtime boundaries", async ({ page }) => {
  const pageErrors = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));

  await page.goto("/");
  await expect(page).toHaveTitle(/知阁/);
  await expect(page.locator("#app-layout")).toBeVisible();
  await expect(page.locator("[data-demo-experience]")).toBeVisible();

  await page.locator("#settings-btn").click();
  await expect(page.locator("#settings-modal")).toBeVisible();
  await expect(page.locator("#answer-mode-note")).toContainText("原文摘录");
  await expect(page.locator("#answer-mode-note")).toContainText("单节点");
  await expect.poll(() => page.evaluate(() => {
    const state = window.zhigeApp?.appState?.snapshot() || {};
    return [
      state.agentMaxSteps === 5,
      Object.prototype.hasOwnProperty.call(state, "agentSelectedTools"),
      Object.prototype.hasOwnProperty.call(state, "agentToolsRendered"),
      Object.prototype.hasOwnProperty.call(state, "lastFocus"),
    ].every(Boolean);
  })).toBeTruthy();
  expect(pageErrors).toEqual([]);
});

test("creates an ACL template and offers it during upload", async ({ page }) => {
  await page.goto("/");
  const kbResponse = await page.request.get("/api/v1/kb");
  expect(kbResponse.ok()).toBeTruthy();
  const kbData = await kbResponse.json();
  const kb = kbData.knowledge_bases.find((item) => item.is_default) || kbData.knowledge_bases[0];
  expect(kb).toBeTruthy();

  const templateName = `E2E 人力资源 ${Date.now()}`;
  const templateResponse = await page.request.post("/api/v1/acl/templates", {
    data: {
      name: templateName,
      kb_id: kb.id,
      acl: "hr,compliance",
      department: "hr",
      description: "浏览器端到端测试模板",
    },
  });
  expect(templateResponse.ok()).toBeTruthy();

  await page.locator("#file-input").setInputFiles({
    name: "e2e-policy.md",
    mimeType: "text/markdown",
    buffer: Buffer.from("# E2E 制度\n\n这是一段端到端测试资料。", "utf-8"),
  });
  await expect(page.locator("#upload-options-modal")).toBeVisible();
  await expect(page.locator("#upload-acl-template")).toContainText(templateName);
});

test("loads demo knowledge and returns a cited answer", async ({ page }) => {
  await page.goto("/");
  await page.locator("[data-demo-experience]").click();
  await expect(page.locator(".message.assistant:not(.streaming)").last()).toContainText(
    /住宿|报销|制度/,
    { timeout: 90_000 },
  );
  await expect(page.locator(".evidence-card").last()).toBeVisible();
  await expect(page.locator(".evidence-source").last()).toBeVisible();
});

test("splits, merges and saves a manually corrected document chunk", async ({ page }) => {
  const filename = `e2e-chunk-${Date.now()}.md`;
  const content = [
    "# 人工切块验证",
    "",
    "差旅申请需要提前一天提交。住宿标准按城市等级执行。",
    "",
    "超出标准的部分由个人承担。",
  ].join("\n");
  const kbResponse = await page.request.get("/api/v1/kb");
  expect(kbResponse.ok()).toBeTruthy();
  const kbData = await kbResponse.json();
  const kb = kbData.knowledge_bases.find((item) => item.is_default) || kbData.knowledge_bases[0];
  expect(kb).toBeTruthy();

  const upload = await page.request.post("/api/v1/ingest", {
    multipart: {
      background: "false",
      kb_id: kb.id,
      file: { name: filename, mimeType: "text/markdown", buffer: Buffer.from(content, "utf-8") },
    },
    timeout: 90_000,
  });
  expect(upload.ok()).toBeTruthy();

  await page.goto("/");
  await page.locator("#docs-btn").click();
  await expect(page.locator("#docs-modal")).toBeVisible();
  await page.locator("#docs-filter").fill(filename);
  await expect(page.locator("[data-doc-open]")).toHaveCount(1);
  await page.locator("[data-doc-open]").click();

  const cards = page.locator(".chunk-card");
  await expect(cards.first()).toBeVisible();
  const initialCount = await cards.count();
  await cards.first().locator(".chunk-split").click();
  await expect(cards).toHaveCount(initialCount + 1);
  await cards.first().locator(".chunk-merge").click();
  await expect(cards).toHaveCount(initialCount);

  const edited = "人工校正：一线城市住宿标准为每晚八百元。";
  await cards.first().locator(".chunk-text").fill(edited);
  await page.locator(".chunk-bulk-save").click();
  await expect(page.locator("#alert-container")).toContainText("已保存");
  await expect(cards.first().locator(".chunk-text")).toHaveValue(edited);
});

test("lists built-in plugin capabilities through the admin market", async ({ page }) => {
  const pageErrors = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));

  await page.goto("/");
  await page.locator("#settings-btn").click();
  await expect(page.locator("#settings-modal")).toBeVisible();
  await expect(page.locator("#admin-open")).toBeVisible({ timeout: 30_000 });
  await page.locator("#admin-open").click();
  await expect(page.locator("#admin-modal")).toBeVisible();
  await page.locator('[data-admin-tab="plugins"]').click();
  await expect(page.locator("#admin-content")).toContainText("插件市场");
  await expect(page.locator("#admin-content")).toContainText("Qdrant REST/本地适配器");
  await expect(page.locator("#admin-content")).toContainText("内置插件随发布配置启用");
  expect(pageErrors).toEqual([]);
});
