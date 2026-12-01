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
