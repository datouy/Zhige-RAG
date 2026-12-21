const { test, expect } = require("@playwright/test");

test("opens the decision operations workbench and loads API state", async ({ page }) => {
  const pageErrors = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));

  const title = `E2E 决策 ${Date.now()}`;
  const created = await page.request.post("/api/v1/decision-cases", {
    data: {
      title,
      decision_type: "order_exception",
      question: "是否批准空运补货？",
      risk_level: "medium",
      action_mode: "assisted",
      visibility: "private",
      requires_approval: true,
    },
  });
  expect(created.ok()).toBeTruthy();

  await page.goto("/");
  await expect(page.locator("#app-layout")).toBeVisible();
  await page.locator("#decision-btn").click();

  await expect(page.locator("#decisions-modal")).toBeVisible();
  await expect(page.locator("#decisions-content")).toContainText("智能组织指标");
  await expect(page.locator("#decision-intake-form")).toBeVisible();
  await expect(page.locator("#decisions-content")).toContainText(title);

  const decision = page.locator("details.decision-case", { hasText: title });
  await decision.locator("summary").click();
  page.once("dialog", (dialog) => dialog.accept("E2E 审批通过"));
  await decision.getByRole("button", { name: "批准" }).click();
  await expect(page.locator("#decisions-content")).toContainText(title);
  await expect.poll(async () => {
    const list = await page.request.get("/api/v1/decision-cases?limit=200");
    const data = await list.json();
    return data.items.find((item) => item.title === title)?.status;
  }).toBe("approved");

  const response = await page.request.get("/api/v1/decision-cases/summary");
  expect(response.ok()).toBeTruthy();
  expect(await response.json()).toHaveProperty("total");
  expect(pageErrors).toEqual([]);
});

test("starts a durable collaboration DAG from the decision workbench", async ({ page }) => {
  const pageErrors = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));
  const kbResponse = await page.request.get("/api/v1/kb");
  const kbData = await kbResponse.json();
  const kb = kbData.knowledge_bases.find((item) => item.is_default) || kbData.knowledge_bases[0];
  const employeeResponse = await page.request.post("/api/v1/agents", {
    data: {
      name: `DAG 产品经理 ${Date.now()}`,
      kb_id: kb.id,
      role_code: "product-manager-e2e",
      department: "product",
      instructions: "负责发布目标、验收标准和回滚体验。",
      allowed_tools: ["search_documents"],
      max_steps: 5,
      status: "active",
    },
  });
  expect(employeeResponse.ok()).toBeTruthy();
  const employee = await employeeResponse.json();
  const title = `持久 DAG 发布评审 ${Date.now()}`;

  await page.goto("/");
  await page.locator("#decision-btn").click();
  await page.locator("#decision-intake-form").waitFor();
  await page.locator("#decision-event-summary").fill(title);
  await page.locator("#decision-question").fill("是否允许进入 5% 灰度？");
  await page.locator("#decision-type").fill("release_review");
  await page.locator("#decision-agent").selectOption(employee.id);
  await page.locator("#decision-collaborate").check();
  await page.locator("#decision-durable").check();
  await page.getByRole("button", { name: "启动协作并创建案例" }).click();

  await expect.poll(async () => {
    const response = await page.request.get("/api/v1/collaboration-runs?limit=50");
    const data = await response.json();
    return data.items.find((item) => item.title === title)?.status;
  }, { timeout: 90_000 }).toMatch(/succeeded|failed/);

  const response = await page.request.get("/api/v1/collaboration-runs?limit=50");
  const data = await response.json();
  const run = data.items.find((item) => item.title === title);
  expect(run.status).toBe("succeeded");
  expect(run.case_id).toBeTruthy();
  expect(run.tasks).toHaveLength(1);
  expect(pageErrors).toEqual([]);
});
