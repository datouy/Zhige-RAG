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
