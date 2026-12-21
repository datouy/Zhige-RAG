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

test("creates a digital employee with production job policy fields", async ({ page }) => {
  await page.goto("/");
  await page.locator("#mode-btn").click();
  await page.locator('[data-mode="agent"]').click();
  await expect(page.locator("#agents-modal")).toBeVisible();
  await page.locator("#agent-new").click();
  await expect(page.locator("#agent-role-code")).toBeVisible();
  await page.locator(".agent-policy-details summary").click();
  await expect(page.locator("#agent-sla")).toBeVisible();
  await expect(page.locator("#agent-escalation")).toBeVisible();

  const name = `E2E 算法工程师 ${Date.now()}`;
  await page.locator("#agent-name").fill(name);
  await page.locator("#agent-role-code").fill("algorithm-engineer-e2e");
  await page.locator("#agent-department").fill("algorithm");
  await page.locator("#agent-save").click();

  await expect.poll(async () => {
    const response = await page.request.get("/api/v1/agents");
    const data = await response.json();
    return data.agents.find((item) => item.name === name)?.role_code;
  }).toBe("algorithm-engineer-e2e");
});

test("claims the primary employee and enforces the three-employee cap", async ({ page }) => {
  const kbResponse = await page.request.get("/api/v1/kb");
  const kbData = await kbResponse.json();
  const kb = kbData.knowledge_bases.find((item) => item.is_default) || kbData.knowledge_bases[0];
  expect(kb).toBeTruthy();

  const employees = [];
  for (let index = 0; index < 4; index += 1) {
    const createResponse = await page.request.post("/api/v1/agents", {
      data: {
        name: `协作范围员工 ${Date.now()}-${index}`,
        kb_id: kb.id,
        role_code: "product-owner-e2e",
        department: "product",
        instructions: "负责产品目标、验收标准和发布协作。",
        allowed_tools: ["search_documents"],
        max_steps: 5,
        status: "active",
      },
    });
    expect(createResponse.ok()).toBeTruthy();
    employees.push(await createResponse.json());
  }

  await page.goto("/");
  await page.locator("#decision-btn").click();
  await page.locator("#decision-intake-form").waitFor();
  await page.locator("#decision-collaborate").check();
  await page.locator("#decision-agent").selectOption(employees[0].id);
  await expect(
    page.locator(`input[name='decision-collaboration-agent'][value='${employees[0].id}']`),
  ).toBeChecked();

  for (const employee of employees.slice(1, 3)) {
    await page.locator(`input[name='decision-collaboration-agent'][value='${employee.id}']`).check();
  }
  const fourthEmployee = page.locator(
    `input[name='decision-collaboration-agent'][value='${employees[3].id}']`,
  );
  await fourthEmployee.click();
  await expect(fourthEmployee).not.toBeChecked();
  await expect(page.locator("#alert-container")).toContainText("最多选择 3 个协作数字员工");
});

test("retrieval lab explains recall stages and hands the query back to chat", async ({ page }) => {
  const kbResponse = await page.request.get("/api/v1/kb");
  expect(kbResponse.ok()).toBeTruthy();
  const kbData = await kbResponse.json();
  const kb = kbData.knowledge_bases.find((item) => item.is_default) || kbData.knowledge_bases[0];
  expect(kb).toBeTruthy();

  const documentName = `retrieval-lab-${Date.now()}.md`;
  const ingestResponse = await page.request.post("/api/v1/ingest", {
    multipart: {
      kb_id: kb.id,
      file: {
        name: documentName,
        mimeType: "text/markdown",
        buffer: Buffer.from(
          "# 差旅管理制度\n\n一线城市出差住宿标准为每晚六百元，报销须在七日内提交。\n\n二线城市住宿标准为每晚四百元。",
          "utf-8",
        ),
      },
    },
  });
  expect(ingestResponse.ok()).toBeTruthy();

  await page.goto("/");
  await expect(page.locator("#app-layout")).toBeVisible();
  await page.locator("#settings-btn").click();
  await expect(page.locator("#settings-modal")).toBeVisible();
  await page.locator("#admin-open").click();
  await expect(page.locator("#admin-modal")).toBeVisible();
  await page.locator('[data-admin-tab="retrieval"]').click();
  await expect(page.locator("#retrieval-lab-form")).toBeVisible();
  await expect(page.locator("#retrieval-lab-kb")).toContainText(kb.name);
  await page.locator("#retrieval-lab-kb").selectOption(kb.id);
  await page.locator("#retrieval-lab-topk").selectOption("4");

  const query = "一线城市出差住宿标准是多少元？";
  await page.locator("#retrieval-lab-query").fill(query);
  await page.locator("#retrieval-lab-submit").click();

  await expect(page.locator("#retrieval-lab-result .retrieval-summary-card")).toContainText(
    "进入回答阶段",
    { timeout: 30_000 },
  );
  await expect(page.locator("#retrieval-lab-result .retrieval-stages")).toContainText("查询改写");
  await expect(page.locator("#retrieval-lab-result .retrieval-stages")).toContainText("相关度门槛");
  await expect(page.locator("#retrieval-lab-result .retrieval-hit").first()).toContainText(/住宿|差旅/);
  await expect(page.locator("#retrieval-lab-result .retrieval-hit-channels").first()).toBeVisible();

  await page.locator("[data-retrieval-ask]").click();
  await expect(page.locator("#admin-modal")).toBeHidden();
  await expect(page.locator("#chat-input")).toHaveValue(query);
});
