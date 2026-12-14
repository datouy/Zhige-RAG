import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "@playwright/test";

const __dirname = fileURLToPath(new URL(".", import.meta.url));
const root = path.resolve(__dirname, "..");
const baseUrl = process.env.BASE_URL || "http://127.0.0.1:8000";

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

(async () => {
  const browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({
    viewport: { width: 1440, height: 1080 },
    locale: "zh-CN",
  });
  const page = await context.newPage();
  const pageErrors = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));

  try {
    const [agentsResponse, kbsResponse] = await Promise.all([
      context.request.get(`${baseUrl}/api/v1/agents`),
      context.request.get(`${baseUrl}/api/v1/kb`),
    ]);
    assert(agentsResponse.ok(), `员工列表接口失败: ${agentsResponse.status()}`);
    assert(kbsResponse.ok(), `知识库接口失败: ${kbsResponse.status()}`);
    const agentsData = await agentsResponse.json();
    const kbsData = await kbsResponse.json();

    const roles = {
      product: agentsData.agents.find((item) => item.role_code === "product-owner"),
      engineering: agentsData.agents.find((item) => item.role_code === "solution-architect"),
      quality: agentsData.agents.find((item) => item.role_code === "quality-risk-officer"),
    };
    for (const [role, agent] of Object.entries(roles)) {
      assert(agent, `缺少岗位员工: ${role}`);
      assert(agent.status === "active", `${agent.name} 不是 active 状态`);
      assert(agent.instructions.length >= 100, `${agent.name} 岗位要求不完整`);
      assert(agent.allowed_tools.includes("search_documents"), `${agent.name} 未获检索工具`);
    }
    const employeeKbs = Object.fromEntries(
      Object.entries(roles).map(([role, agent]) => [
        role,
        kbsData.knowledge_bases.find((item) => item.id === agent.kb_id),
      ]),
    );
    for (const [role, kb] of Object.entries(employeeKbs)) {
      assert(kb, `${role} 员工未绑定知识库`);
      assert(kb.doc_count >= 1, `${kb.name} 没有岗位资料`);
      assert(kb.chunk_count >= 10, `${kb.name} 索引分块不足`);
    }
    assert(
      new Set(Object.values(employeeKbs).map((item) => item.id)).size === 3,
      "三名数字员工没有使用三个独立知识库",
    );

    await page.goto(baseUrl, { waitUntil: "domcontentloaded" });
    await page.locator("#decision-btn").waitFor({ state: "visible" });
    await page.locator("#decision-btn").click();
    await page.locator("#decision-intake-form").waitFor({ state: "visible" });

    const collaborationToggle = page.locator("#decision-collaborate");
    await collaborationToggle.check();
    const collaborationChoices = page.locator(
      "input[name='decision-collaboration-agent']",
    );
    assert((await collaborationChoices.count()) >= 3, "协作员工选择器少于 3 人");

    await page.locator("#decision-agent").selectOption(roles.product.id);
    const productChoice = page.locator(
      `input[name='decision-collaboration-agent'][value='${roles.product.id}']`,
    );
    assert(await productChoice.isChecked(), "选择主员工后未自动勾选产品负责人");

    await page.locator(
      `input[name='decision-collaboration-agent'][value='${roles.engineering.id}']`,
    ).check();
    await page.locator(
      `input[name='decision-collaboration-agent'][value='${roles.quality.id}']`,
    ).check();
    assert((await collaborationChoices.evaluateAll((items) => items.filter((item) => item.checked).length)) === 3, "三人协作选择失败");

    const extraAgent = agentsData.agents.find(
      (item) => ![roles.product.id, roles.engineering.id, roles.quality.id].includes(item.id),
    );
    let limitGuardObserved = false;
    if (extraAgent) {
      await page.locator(
        `input[name='decision-collaboration-agent'][value='${extraAgent.id}']`,
      ).click();
      await page.locator("#alert-container .alert-error").waitFor({ state: "visible" });
      limitGuardObserved = (await page.locator("#alert-container").textContent()).includes(
        "最多选择 3 个协作数字员工",
      );
      assert(limitGuardObserved, "第四名员工未被前端协作上限拦截");
      assert((await collaborationChoices.evaluateAll((items) => items.filter((item) => item.checked).length)) === 3, "协作员工上限拦截后仍超过 3 人");
    }

    const eventId = `live-ui-${Date.now()}`;
    const eventSummary =
      "企业知识库计划本周五晚从 2 个小范围内测部门扩大到全公司 8000 名员工。现有一份 30 天内测报告、120 份反馈和单部门 P95 1.8 秒数据；全量容量压测、文档权限审计、生产回滚演练尚未完成，部分高频问题仍依赖人工复核。业务方希望先全量上线后再根据投诉补证据。";
    const question =
      "是否批准本周五全公司全量上线？请产品需求负责人、技术架构师、质量与风险官分别认领本岗位工作，形成联合发布建议，并明确必须由人类审批的事项。";
    await page.locator("#decision-event-summary").fill(eventSummary);
    await page.locator("#decision-question").fill(question);
    await page.locator("#decision-action-mode").selectOption("assisted");
    await page.locator("#decision-visibility").selectOption("organization");
    const checkedAgentIdsBeforeSubmit = await collaborationChoices.evaluateAll((items) =>
      items.filter((item) => item.checked).map((item) => item.value),
    );
    assert(checkedAgentIdsBeforeSubmit.length === 3, "提交前协作员工不是 3 人");
    const formScreenshotPath = path.join(
      root,
      "docs",
      "assets",
      "digital_employee_collaboration_form_live_20261214.png",
    );
    await page.locator("#decision-collaboration-agents-wrap").scrollIntoViewIfNeeded();
    await page.screenshot({ path: formScreenshotPath, fullPage: true });

    const [intakeResponse] = await Promise.all([
      page.waitForResponse(
        (response) =>
          response.url().endsWith("/api/v1/decision-cases/intake") &&
          response.request().method() === "POST",
        { timeout: 180_000 },
      ),
      page.locator("#decision-intake-form button[type='submit']").click(),
    ]);
    assert(intakeResponse.ok(), `协作任务提交失败: ${intakeResponse.status()} ${await intakeResponse.text()}`);
    const caseData = await intakeResponse.json();
    assert(caseData.id, "决策案例未返回 ID");
    assert(caseData.status === "pending_review", `案例状态异常: ${caseData.status}`);
    assert(caseData.requires_approval === true, "高风险协作案例未进入人工审批");
    assert(caseData.evidence.length >= 9, `跨知识库证据不足: ${caseData.evidence.length}`);

    const detailResponse = await context.request.get(
      `${baseUrl}/api/v1/decision-cases/${caseData.id}`,
    );
    assert(detailResponse.ok(), `案例详情读取失败: ${detailResponse.status()}`);
    const detail = await detailResponse.json();

    const runsResponse = await context.request.get(
      `${baseUrl}/api/v1/agent-runs?case_id=${encodeURIComponent(caseData.id)}&limit=20`,
    );
    assert(runsResponse.ok(), `运行记录读取失败: ${runsResponse.status()}`);
    const runs = (await runsResponse.json()).items;
    assert(runs.length === 3, `协作运行记录不是 3 条: ${runs.length}`);
    assert(runs.every((run) => run.status === "succeeded"), "存在未成功的协作运行");
    assert(new Set(runs.map((run) => run.kb_id)).size === 3, "运行记录没有分别使用三个知识库");
    assert(
      new Set(runs.map((run) => run.agent_id)).size === 3,
      "运行记录没有覆盖三名员工",
    );
    assert(
      runs.every((run) => (run.metadata?.task || "").includes("职责认领")),
      "运行记录缺少岗位任务认领说明",
    );

    await page.locator("#decision-intake-form").waitFor({ state: "visible", timeout: 30_000 });
    const caseCard = page.locator("details.decision-case", { hasText: eventSummary.slice(0, 24) }).first();
    await caseCard.waitFor({ state: "visible", timeout: 30_000 });
    await caseCard.locator("summary").click();

    const screenshotPath = path.join(
      root,
      "docs",
      "assets",
      "digital_employee_collaboration_live_20261214.png",
    );
    await page.screenshot({ path: screenshotPath, fullPage: true });

    const evidenceSources = new Set(caseData.evidence.map((item) => item.source).filter(Boolean));
    const expectedSources = {
      "product_owner_standard.md": employeeKbs.product.name,
      "technical_architect_standard.md": employeeKbs.engineering.name,
      "quality_risk_standard.md": employeeKbs.quality.name,
    };
    for (const source of Object.keys(expectedSources)) {
      assert(evidenceSources.has(source), `最终证据未覆盖 ${source}`);
    }

    const result = {
      verified_at: new Date().toISOString(),
      base_url: baseUrl,
      source_event_id: caseData.source_event_id || eventId,
      case: {
        id: caseData.id,
        title: caseData.title,
        status: caseData.status,
        risk_level: caseData.risk_level,
        requires_approval: caseData.requires_approval,
        evidence_count: caseData.evidence.length,
        evidence_sources: [...evidenceSources].sort(),
        token_usage: caseData.token_usage,
        cost_amount: caseData.cost_amount,
        recommendation: caseData.recommendation,
        decision_basis: caseData.decision_basis,
      },
      employees: Object.fromEntries(
        Object.entries(roles).map(([role, agent]) => [
          role,
          {
            id: agent.id,
            name: agent.name,
            role_code: agent.role_code,
            kb_id: agent.kb_id,
            kb_name: employeeKbs[role].name,
            kb_chunks: employeeKbs[role].chunk_count,
            instructions_chars: agent.instructions.length,
          },
        ]),
      ),
      agent_runs: runs.map((run) => ({
        id: run.id,
        agent_id: run.agent_id,
        employee_name: agentsData.agents.find((item) => item.id === run.agent_id)?.name,
        kb_id: run.kb_id,
        status: run.status,
        task: run.metadata?.task,
        evidence_count: (run.evidence || []).length,
        latency_ms: run.latency_ms,
        token_usage: run.token_usage,
        cost_amount: run.cost_amount,
      })),
      ui_checks: {
        decision_workbench_opened: true,
        collaboration_selector_count: await collaborationChoices.count(),
        collaboration_limit_guard_observed: limitGuardObserved,
        checked_agent_ids_before_submit: checkedAgentIdsBeforeSubmit,
        checked_employee_names_before_submit: checkedAgentIdsBeforeSubmit.map(
          (id) => agentsData.agents.find((item) => item.id === id)?.name,
        ),
        case_rendered_in_queue: await caseCard.isVisible(),
        screenshot: path.relative(root, screenshotPath).replaceAll("\\", "/"),
        form_screenshot: path.relative(root, formScreenshotPath).replaceAll("\\", "/"),
        page_errors: pageErrors,
      },
      detail_keys: Object.keys(detail).sort(),
    };
    const outputPath = path.join(
      root,
      "data",
      "eval",
      "digital_employee_collaboration_live_20261214.json",
    );
    fs.writeFileSync(outputPath, JSON.stringify(result, null, 2), "utf8");
    process.stdout.write(`${JSON.stringify(result, null, 2)}\n`);
  } finally {
    await browser.close();
  }
})().catch((error) => {
  console.error(error.stack || error.message);
  process.exitCode = 1;
});
