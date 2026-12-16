import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "@playwright/test";

const __dirname = fileURLToPath(new URL(".", import.meta.url));
const root = path.resolve(__dirname, "..");
const args = process.argv.slice(2);

function option(name, fallback = null) {
  const index = args.indexOf(name);
  return index >= 0 && args[index + 1] ? args[index + 1] : fallback;
}

const baseUrl = option("--base-url", process.env.BASE_URL || "http://127.0.0.1:8765").replace(/\/$/, "");
const outputPath = option(
  "--output",
  path.join(root, "docs", "organization_live_verification_20261216.json"),
);
const shotDir = path.join(root, "docs", "assets");

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

function screenshotPath(name) {
  fs.mkdirSync(shotDir, { recursive: true });
  return path.join(shotDir, name);
}

async function responseJson(response, expected = 200) {
  assert(
    response.status() === expected,
    `HTTP ${response.status()}, 期望 ${expected}: ${(await response.text()).slice(0, 600)}`,
  );
  return response.json();
}

async function assertNoHorizontalOverflow(page, label) {
  const sizes = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    innerWidth: window.innerWidth,
  }));
  assert(
    sizes.scrollWidth <= sizes.innerWidth + 1,
    `${label}出现横向溢出：scrollWidth=${sizes.scrollWidth}, innerWidth=${sizes.innerWidth}`,
  );
  return sizes;
}

async function selectTab(page, tab) {
  await page.locator(`[data-org-tab="${tab}"]`).click();
  await page.waitForFunction(
    (value) => document.querySelector(`[data-org-tab="${value}"]`)?.getAttribute("aria-selected") === "true",
    tab,
  );
}

async function resetWorkspaceScroll(page) {
  await page.evaluate(() => {
    window.scrollTo(0, 0);
    const workspace = document.querySelector("#organization-workspace");
    if (workspace) workspace.scrollTop = 0;
  });
  await page.waitForTimeout(80);
}

async function closeModal(page) {
  await page.locator("#modal .modal-close").click();
  await page.locator("#modal").waitFor({ state: "hidden", timeout: 10000 });
}

const browser = await chromium.launch({ headless: true });
const context = await browser.newContext({
  viewport: { width: 1440, height: 1080 },
  locale: "zh-CN",
  timezoneId: "Asia/Shanghai",
});
const page = await context.newPage();
const pageErrors = [];
const consoleErrors = [];
const screenshots = {};

page.on("pageerror", (error) => pageErrors.push(error.stack || error.message));
page.on("console", (message) => {
  if (message.type() === "error") {
    consoleErrors.push({ text: message.text(), url: message.location()?.url || "" });
  }
});

try {
  const overview = await responseJson(
    await context.request.get(`${baseUrl}/api/v1/organization`),
  );
  assert(overview.model?.valid === true, "组织模型校验未通过");
  assert(overview.summary?.total_roles === 38, `岗位数不是 38: ${overview.summary?.total_roles}`);
  assert(overview.summary?.active_employees === 38, `在岗员工数不是 38: ${overview.summary?.active_employees}`);
  assert(overview.summary?.department_count === 7, `部门数不是 7: ${overview.summary?.department_count}`);
  assert(overview.summary?.knowledge_bases === 7, `部门知识库数不是 7: ${overview.summary?.knowledge_bases}`);
  assert(Array.isArray(overview.employees) && overview.employees.length === 38, "员工列表不是 38 人");
  assert(overview.employees.every((item) => item.activity && typeof item.activity === "object"), "员工缺少近期履职数据");
  const approvalQueue = overview.approval_queue || [];
  const companyApprovalRuns = approvalQueue.filter((item) => item.source_kind === "company_run");
  const independentDecisionCases = approvalQueue.filter((item) => item.source_kind === "decision_case");
  const actionableApprovalCount = approvalQueue.filter((item) => item.can_review).length;
  assert(
    approvalQueue.length === overview.summary.pending_approval_items,
    "统一审批队列数量与待审批总数不一致",
  );
  assert(
    actionableApprovalCount === overview.summary.pending_approvals,
    "当前用户可处理审批数与汇总不一致",
  );
  const overviewJson = JSON.stringify(overview);
  assert(!overviewJson.includes('"instructions"'), "组织总览泄露了 instructions");
  assert(!/password/i.test(overviewJson), "组织总览包含 password");

  await page.goto(`${baseUrl}/?mode=company`, { waitUntil: "domcontentloaded" });
  await page.locator(".org-shell").waitFor({ state: "visible", timeout: 30000 });
  await page.locator(".org-employee-card").first().waitFor({ state: "visible", timeout: 20000 });
  assert((await page.locator("#mode-label").innerText()).trim() === "我的智能组织", "未进入我的智能组织");
  const timeProbe = await page.evaluate(() => ({
    naiveUtc: window.zhigeApp.organizationFormatTime("2026-12-15T03:32:00"),
    zuluUtc: window.zhigeApp.organizationFormatTime("2026-12-15T03:32:00Z"),
    explicitOffset: window.zhigeApp.organizationFormatTime("2026-12-15T11:32:00+08:00"),
  }));
  assert(
    Object.values(timeProbe).every((value) => value.includes("11:32")),
    `UTC 时间未转换为北京时间: ${JSON.stringify(timeProbe)}`,
  );

  const tabs = (await page.locator(".org-tabs button").allInnerTexts()).map((item) => item.replace(/\s+/g, " ").trim());
  assert(tabs.length === 4, `页签数量不是 4: ${tabs.join(" | ")}`);
  assert(tabs.some((item) => item.startsWith("我的员工")), "缺少“我的员工”页签");
  assert(tabs.some((item) => item.startsWith("待我审批")), "缺少“待我审批”页签");
  assert(await page.locator(".org-employee-card").count() === overview.employees.length, "员工卡片数与接口不一致");
  const algorithmEmployee = overview.employees.find((item) => item.role_code === "algorithm-engineer")
    || overview.employees[0];
  const recentEmployees = overview.employees.filter((item) => (
    Array.isArray(item.activity?.recent_activity) && item.activity.recent_activity.length > 0
  ));
  assert(
    await page.locator(".org-employee-latest").count() === overview.employees.length,
    "员工卡片缺少最近履职摘要区域",
  );
  const latestSummaries = await page.locator(".org-employee-latest strong").allInnerTexts();
  assert(
    latestSummaries.filter((item) => !item.includes("暂无个人办理记录")).length === recentEmployees.length,
    "员工卡片最近履职数量与接口不一致",
  );
  const profileEmployee = recentEmployees[0] || algorithmEmployee;

  await resetWorkspaceScroll(page);
  screenshots.desktop_employees = screenshotPath("my_org_employees_desktop_20261216.png");
  await page.screenshot({ path: screenshots.desktop_employees });
  const desktopOverflow = await assertNoHorizontalOverflow(page, "桌面我的员工");

  const agentsPayload = await responseJson(await context.request.get(`${baseUrl}/api/v1/agents`));
  const agentCount = Array.isArray(agentsPayload.agents) ? agentsPayload.agents.length : 0;
  assert(agentCount === overview.employees.length, "员工管理接口与组织总览人数不一致");
  await page.locator("[data-org-open-agents]").first().click();
  await page.locator("#agents-modal").waitFor({ state: "visible", timeout: 10000 });
  await page.waitForFunction(
    (expected) => document.querySelectorAll("#agents-list .agent-row").length === expected,
    agentCount,
  );
  assert((await page.locator("#agents-modal").innerText()).includes("数字员工管理"), "数字员工管理弹窗标题缺失");
  const agentRows = page.locator("#agents-list .agent-row");
  assert(await agentRows.count() === agentCount, "员工管理列表数量与接口不一致");
  const firstAgentRow = await agentRows.first().innerText();
  assert(firstAgentRow.includes("在岗") && firstAgentRow.includes("项工具"), "员工管理行未显示中文状态或工具数");
  const toggleLabels = (await page.locator("#agents-list [data-agent-toggle]").allInnerTexts())
    .map((item) => item.trim());
  assert(toggleLabels.every((label) => ["暂停接单", "恢复接单", "重新启用"].includes(label)), "员工管理行缺少中文状态操作");
  screenshots.agents_modal = screenshotPath("my_org_agents_modal_20261216.png");
  await page.screenshot({ path: screenshots.agents_modal });
  await page.locator("#agents-list [data-agent-edit]").first().click();
  await page.locator("#agent-form").waitFor({ state: "visible", timeout: 10000 });
  const policyOpen = await page.locator(".agent-policy-details").evaluate((element) => element.open);
  assert(policyOpen === false, "高级治理规则默认应折叠");
  const agentFormText = await page.locator("#agent-form").innerText();
  assert(
    agentFormText.includes("员工名称")
      && agentFormText.includes("岗位职责与工作说明")
      && agentFormText.includes("高级治理规则")
      && agentFormText.includes("在岗 · 可接任务"),
    "员工编辑表单中文文案不完整",
  );
  await page.locator("#agent-cancel").click();
  await page.locator("#agents-list-view").waitFor({ state: "visible" });
  await page.locator("#agents-modal .modal-close").click();
  await page.locator("#agents-modal").waitFor({ state: "hidden", timeout: 10000 });

  await page.locator("[data-org-employee-search]").fill("算法");
  await page.waitForFunction(
    (id) => Boolean(document.querySelector(`[data-employee-card="${CSS.escape(id)}"]`)),
    algorithmEmployee.id,
  );
  const searchCount = await page.locator(".org-employee-card").count();
  assert(searchCount >= 1, "搜索“算法”没有匹配员工");
  await page.locator("[data-org-employee-search]").fill("");
  const techExpected = overview.employees.filter((item) => item.department_code === "technology_data").length;
  await page.locator("[data-org-employee-department]").selectOption("technology_data");
  await page.waitForFunction(
    (expected) => document.querySelectorAll(".org-employee-card").length === expected,
    techExpected,
  );
  await page.locator("[data-org-employee-department]").selectOption("all");
  await page.waitForFunction(
    (expected) => document.querySelectorAll(".org-employee-card").length === expected,
    overview.employees.length,
  );

  await page.locator(`[data-org-employee="${profileEmployee.id}"]`).click();
  await page.locator("#modal").waitFor({ state: "visible", timeout: 10000 });
  const profileTitle = await page.locator("#modal-title").innerText();
  const profileText = await page.locator("#modal-body").innerText();
  assert(profileTitle.includes("数字员工档案"), "员工档案弹窗标题缺失");
  assert(profileText.includes("主要职责"), "员工档案缺少职责");
  assert(profileText.includes("审批边界"), "员工档案缺少审批边界");
  assert(profileText.includes("近 30 天办理"), "员工档案缺少履职统计");
  assert(profileText.includes("最近办理记录"), "员工档案缺少最近办理记录");
  if ((profileEmployee.activity?.recent_activity || []).length) {
    assert(await page.locator("#modal .org-recent-list li").count() >= 1, "员工档案未展示最近履职明细");
  }
  screenshots.employee_profile = screenshotPath("my_org_employee_profile_20261216.png");
  await page.screenshot({ path: screenshots.employee_profile });
  await closeModal(page);

  await selectTab(page, "structure");
  await page.locator(".org-dept-card").first().waitFor({ state: "visible" });
  assert(await page.locator(".org-dept-card").count() === 7, "组织架构未显示 7 个部门");
  assert(await page.locator(".org-level-card").count() === 4, "组织架构未显示 4 个层级");
  assert(await page.locator(".org-role-chip").count() === 38, "组织架构未显示 38 个岗位");
  await resetWorkspaceScroll(page);
  screenshots.structure = screenshotPath("my_org_structure_20261216.png");
  await page.screenshot({ path: screenshots.structure });
  await page.locator('[data-org-role="algorithm-engineer"]').first().click();
  await page.locator("#modal").waitFor({ state: "visible" });
  const roleText = await page.locator("#modal-body").innerText();
  assert(roleText.includes("岗位使命") && roleText.includes("主要职责") && roleText.includes("审批边界"), "岗位说明内容不完整");
  await closeModal(page);

  await selectTab(page, "runs");
  await page.locator(".org-runs-layout").waitFor({ state: "visible" });
  await page.waitForFunction(
    (expected) => document.querySelectorAll(".org-run-item").length === expected,
    overview.recent_runs.length,
  );

  if (overview.recent_runs.length) {
    const targetRun = overview.recent_runs.find((item) => item.needs_review) || overview.recent_runs[0];
    const reviewExpected = overview.recent_runs.filter((item) => item.needs_review).length;
    if (reviewExpected > 0) {
      await page.locator("[data-org-run-filter]").selectOption("review");
      await page.waitForFunction(
        (expected) => document.querySelectorAll(".org-run-item").length === expected,
        reviewExpected,
      );
    }
    await page.locator("[data-org-run-filter]").selectOption("all");
    await page.locator("[data-org-run-search]").fill(targetRun.title);
    await page.waitForFunction(() => document.querySelectorAll(".org-run-item").length >= 1);
    await page.locator("[data-org-run-search]").fill("");
    await page.waitForFunction(
      (expected) => document.querySelectorAll(".org-run-item").length === expected,
      overview.recent_runs.length,
    );

    const runDetail = await responseJson(
      await context.request.get(`${baseUrl}/api/v1/collaboration-runs/${encodeURIComponent(targetRun.id)}`),
    );
    await page.locator(`[data-org-run="${targetRun.id}"]`).click();
    await page.waitForFunction(
      ({ id, title }) => {
        const active = document.querySelector(`[data-org-run="${id}"].is-active`);
        const heading = document.querySelector("#org-run-detail h3");
        return Boolean(active && heading && heading.textContent.trim() === title.trim());
      },
      { id: targetRun.id, title: targetRun.title },
      { timeout: 20000 },
    );
    await page.waitForFunction(
      (expected) => document.querySelectorAll("#org-run-detail .org-task-card").length === expected,
      (runDetail.tasks || []).length,
      { timeout: 20000 },
    );
    assert(await page.locator("#org-run-detail .org-dag-level").count() === 4, "任务详情未显示四层办理过程");

    if (targetRun.needs_review) {
      await page.locator('#org-run-detail [data-org-case-action="approve"]').waitFor({ state: "visible", timeout: 15000 });
      const caseOrder = await page.evaluate(() => {
        const caseCard = document.querySelector("#org-run-detail .org-case-card");
        const flowHead = document.querySelector("#org-run-detail .org-flow-head");
        return {
          caseTop: caseCard?.getBoundingClientRect().top ?? -1,
          flowTop: flowHead?.getBoundingClientRect().top ?? -1,
          caseBeforeFlow: Boolean(
            caseCard && flowHead && (caseCard.compareDocumentPosition(flowHead) & Node.DOCUMENT_POSITION_FOLLOWING),
          ),
        };
      });
      assert(caseOrder.caseBeforeFlow, "待审批事项没有排在办理流程之前");
      assert(await page.locator("#org-run-detail .org-case-brief").count() >= 1, "长审批原文缺少摘要");
      const fullTextOpen = await page.locator("#org-run-detail .org-case-fulltext").first().evaluate((element) => element.open);
      assert(fullTextOpen === false, "完整审批原文默认应折叠");
      const presetLabels = (await page.locator("[data-org-review-preset]").allInnerTexts()).map((item) => item.trim());
      assert(presetLabels.every((label) => label.startsWith("填入：")), `常用审批意见标签不够明确: ${presetLabels.join(" | ")}`);
      await page.locator('[data-org-review-preset="approve"]').click();
      const approveNote = await page.locator("[data-org-review-note]").inputValue();
      assert(approveNote.includes("同意"), "点击“同意办理”常用意见后未填入文本框");
      await page.locator('[data-org-review-preset="request_changes"]').click();
      const changesNote = await page.locator("[data-org-review-note]").inputValue();
      assert(changesNote.includes("补充"), "点击“补充依据”常用意见后未填入文本框");
      await page.locator("[data-org-review-note]").fill("");
      await page.locator("#org-run-detail .org-case-card").scrollIntoViewIfNeeded();
      await page.waitForTimeout(120);
      screenshots.approval_detail = screenshotPath("my_org_approval_detail_20261216.png");
      await page.screenshot({ path: screenshots.approval_detail });
    }
  }

  await selectTab(page, "approvals");
  let decisionDetailVerified = false;
  let decisionDetailOverflow = null;
  let mobileDecisionDetailOverflow = null;
  let mobileDecisionLayout = null;
  if (approvalQueue.length) {
    await page.locator(".org-approval-card").first().waitFor({ state: "visible" });
    assert(await page.locator(".org-approval-card").count() === approvalQueue.length, "待审批卡片数与接口不一致");
    assert(
      await page.locator(".org-approval-card .org-origin-chip.is-run").count() === companyApprovalRuns.length,
      "组织任务来源角标数量与接口不一致",
    );
    const approvalCardTexts = await page.locator(".org-approval-card").allInnerTexts();
    assert(
      approvalCardTexts.filter((text) => text.includes("决策事项")).length === independentDecisionCases.length,
      "独立决策事项未完整进入统一审批队列",
    );
    assert(
      await page.locator(".org-approval-card .org-due-chip.is-overdue").count()
        === approvalQueue.filter((item) => item.sla_overdue).length,
      "超期审批角标数量与接口不一致",
    );
    await resetWorkspaceScroll(page);
    screenshots.approvals = screenshotPath("my_org_approvals_desktop_20261216.png");
    await page.screenshot({ path: screenshots.approvals });

    const standaloneCase = independentDecisionCases[0];
    if (standaloneCase) {
      await page.locator(`[data-org-approval-case="${standaloneCase.case_id}"]`).first().click();
      await page.locator("#org-approval-detail").waitFor({ state: "visible", timeout: 10000 });
      await page.waitForFunction(() => {
        const detail = document.querySelector("#org-approval-detail");
        return Boolean(detail && detail.innerText.includes("关键依据"));
      });
      const detailText = await page.locator("#org-approval-detail").innerText();
      assert(detailText.includes("独立决策事项"), "独立决策详情来源标签缺失");
      assert(detailText.includes("需要决定的问题"), "独立决策详情缺少待决定问题");
      assert(detailText.includes("关键依据"), "独立决策详情缺少关键依据");
      assert(detailText.includes(standaloneCase.title), "独立决策详情标题与队列不一致");
      assert(
        !(await page.locator("#org-approval-detail").innerText()).includes("正在读取审批材料"),
        "独立决策详情仍停留在加载状态",
      );
      if (standaloneCase.can_review) {
        await page.locator('#org-approval-detail [data-org-case-action="approve"]').waitFor({ state: "visible" });
        await page.locator('#org-approval-detail [data-org-review-preset="approve"]').click();
        const presetNote = await page.locator('#org-approval-detail [data-org-review-note]').inputValue();
        assert(presetNote.includes("同意"), "独立决策常用意见未填入审批说明");
      }
      await resetWorkspaceScroll(page);
      decisionDetailOverflow = await assertNoHorizontalOverflow(page, "桌面独立决策详情");
      screenshots.decision_detail = screenshotPath("my_org_decision_detail_20261216.png");
      await page.screenshot({ path: screenshots.decision_detail });
      await page.locator("[data-org-approval-close]").click();
      await page.locator("#org-approval-detail").waitFor({ state: "detached", timeout: 10000 });
      decisionDetailVerified = true;
    }

    if (companyApprovalRuns.length) {
      await page.locator("[data-org-approval-run]").first().click();
      await page.locator('#org-run-detail [data-org-case-action="approve"]').waitFor({ state: "visible", timeout: 15000 });
      await page.waitForFunction(
        () => document.querySelector('[data-org-tab="runs"]')?.getAttribute("aria-selected") === "true",
      );
    }
  } else {
    assert((await page.locator(".org-empty-state").innerText()).includes("当前没有待审批事项"), "空审批队列文案缺失");
  }

  await page.setViewportSize({ width: 390, height: 844 });
  await selectTab(page, "employees");
  await page.locator(".org-employee-card").first().waitFor({ state: "visible" });
  await resetWorkspaceScroll(page);
  const mobileEmployeesOverflow = await assertNoHorizontalOverflow(page, "移动端我的员工");
  const mobileTabLayout = await page.evaluate(() => {
    const rects = [...document.querySelectorAll(".org-tabs button")].map((element) => {
      const rect = element.getBoundingClientRect();
      return { left: rect.left, right: rect.right, top: rect.top, width: rect.width };
    });
    const rows = [...new Set(rects.map((item) => Math.round(item.top)))].sort((a, b) => a - b);
    return { rects, rows, innerWidth: window.innerWidth };
  });
  assert(mobileTabLayout.rects.length === 4, "移动端页签不是 4 个");
  assert(mobileTabLayout.rows.length === 2, `移动端页签不是 2×2 排列: ${JSON.stringify(mobileTabLayout.rows)}`);
  assert(
    mobileTabLayout.rects.every((item) => item.left >= -1 && item.right <= mobileTabLayout.innerWidth + 1),
    "移动端页签超出屏幕",
  );
  screenshots.mobile_home = screenshotPath("my_org_mobile_home_20261216.png");
  await page.screenshot({ path: screenshots.mobile_home });
  await page.evaluate(() => {
    const workspace = document.querySelector("#organization-workspace");
    if (workspace) workspace.scrollTop = Math.max(0, workspace.scrollTop + 235);
  });
  await page.waitForTimeout(100);
  screenshots.mobile_employees = screenshotPath("my_org_mobile_employees_20261216.png");
  await page.screenshot({ path: screenshots.mobile_employees });

  await selectTab(page, "runs");
  await page.locator(".org-runs-layout").waitFor({ state: "visible" });
  if (await page.locator("[data-org-back-runs]").isVisible().catch(() => false)) {
    await page.locator("[data-org-back-runs]").click();
  }
  await page.waitForFunction(() => {
    const layout = document.querySelector(".org-runs-layout");
    return Boolean(layout && !layout.classList.contains("is-detail-open"));
  });
  await page.locator(".org-run-item").first().waitFor({ state: "visible" });
  const mobileListOverflow = await assertNoHorizontalOverflow(page, "移动端任务列表");
  await page.locator(".org-run-item").first().click();
  await page.waitForFunction(() =>
    document.querySelector(".org-runs-layout")?.classList.contains("is-detail-open"),
  );
  await page.locator("[data-org-back-runs]").waitFor({ state: "visible" });
  await page.locator("#org-run-detail .org-task-card").first().waitFor({ state: "visible" });
  const mobileDetailOverflow = await assertNoHorizontalOverflow(page, "移动端任务详情");
  await page.locator("#org-run-detail").evaluate((element) => element.scrollIntoView({ block: "start" }));
  await page.waitForTimeout(100);
  screenshots.mobile_run_detail = screenshotPath("my_org_mobile_run_detail_20261216.png");
  await page.screenshot({ path: screenshots.mobile_run_detail });

  let mobileApprovalsOverflow = null;
  if (approvalQueue.length) {
    await selectTab(page, "approvals");
    await page.locator(".org-approval-card").first().waitFor({ state: "visible" });
    await page.locator("#org-tab-content").evaluate((element) => element.scrollIntoView({ block: "start" }));
    await page.waitForTimeout(100);
    mobileApprovalsOverflow = await assertNoHorizontalOverflow(page, "移动端待我审批");
    screenshots.mobile_approvals = screenshotPath("my_org_mobile_approvals_20261216.png");
    await page.screenshot({ path: screenshots.mobile_approvals });
    const mobileStandaloneCase = independentDecisionCases[0];
    if (mobileStandaloneCase) {
      await page.locator(`[data-org-approval-case="${mobileStandaloneCase.case_id}"]`).first().click();
      await page.locator("#org-approval-detail").waitFor({ state: "visible", timeout: 10000 });
      await page.waitForFunction(() => {
        const detail = document.querySelector("#org-approval-detail");
        return Boolean(detail && detail.innerText.includes("关键依据"));
      });
      mobileDecisionDetailOverflow = await assertNoHorizontalOverflow(page, "移动端独立决策详情");
      mobileDecisionLayout = await page.evaluate(() => {
        const detail = document.querySelector("#org-approval-detail");
        if (!detail) return null;
        const detailRect = detail.getBoundingClientRect();
        const buttons = [...detail.querySelectorAll("button")].map((button) => {
          const rect = button.getBoundingClientRect();
          return { left: rect.left, right: rect.right, width: rect.width };
        });
        return {
          innerWidth: window.innerWidth,
          detail: { left: detailRect.left, right: detailRect.right, width: detailRect.width },
          buttons,
        };
      });
      assert(mobileDecisionLayout, "移动端独立决策详情未渲染");
      assert(
        mobileDecisionLayout.detail.left >= -1
          && mobileDecisionLayout.detail.right <= mobileDecisionLayout.innerWidth + 1,
        `移动端独立决策详情超出屏幕: ${JSON.stringify(mobileDecisionLayout.detail)}`,
      );
      assert(
        mobileDecisionLayout.buttons.every((item) => (
          item.left >= mobileDecisionLayout.detail.left - 1
            && item.right <= mobileDecisionLayout.detail.right + 1
        )),
        `移动端审批按钮超出详情区域: ${JSON.stringify(mobileDecisionLayout.buttons)}`,
      );
      await page.locator("#org-approval-detail").evaluate((element) => {
        element.scrollIntoView({ block: "start" });
      });
      await page.waitForTimeout(150);
      screenshots.mobile_decision_detail = screenshotPath("my_org_mobile_decision_detail_20261216.png");
      await page.screenshot({ path: screenshots.mobile_decision_detail });
      await page.locator("[data-org-approval-close]").click();
      await page.locator("#org-approval-detail").waitFor({ state: "detached", timeout: 10000 });
    }
    if (companyApprovalRuns.length) {
      await page.locator("[data-org-approval-run]").first().click();
      await page.locator("[data-org-back-runs]").waitFor({ state: "visible" });
      await page.locator('#org-run-detail [data-org-case-action="approve"]').waitFor({ state: "visible", timeout: 15000 });
      await page.waitForTimeout(500);
      screenshots.mobile_approval_detail = screenshotPath("my_org_mobile_approval_detail_20261216.png");
      await page.screenshot({ path: screenshots.mobile_approval_detail });
    }
  }

  await page.waitForTimeout(200);
  assert(pageErrors.length === 0, `页面运行错误: ${pageErrors.join(" | ")}`);
  assert(consoleErrors.length === 0, `浏览器控制台错误: ${JSON.stringify(consoleErrors)}`);

  const relative = (filePath) => path.relative(root, filePath).replaceAll("\\", "/");
  const result = {
    verified_at: new Date().toISOString(),
    base_url: baseUrl,
    organization: {
      model_valid: overview.model.valid,
      departments: overview.summary.department_count,
      ready_departments: overview.summary.ready_departments,
      total_roles: overview.summary.total_roles,
      active_employees: overview.summary.active_employees,
      knowledge_bases: overview.summary.knowledge_bases,
      company_runs: overview.summary.company_runs,
      approval_queue: approvalQueue.length,
      actionable_approvals: actionableApprovalCount,
      approval_sources: {
        company_run: companyApprovalRuns.length,
        decision_case: independentDecisionCases.length,
      },
    },
    ui: {
      tabs,
      time_probe: timeProbe,
      employee_cards: overview.employees.length,
      employees_with_recent_activity: recentEmployees.length,
      employee_search_matches: searchCount,
      department_filter_matches: techExpected,
      desktop_overflow: desktopOverflow,
      decision_detail_verified: decisionDetailVerified,
      decision_detail_overflow: decisionDetailOverflow,
      mobile_employees_overflow: mobileEmployeesOverflow,
      mobile_list_overflow: mobileListOverflow,
      mobile_detail_overflow: mobileDetailOverflow,
      mobile_approvals_overflow: mobileApprovalsOverflow,
      mobile_decision_detail_overflow: mobileDecisionDetailOverflow,
      mobile_decision_layout: mobileDecisionLayout,
      mobile_tab_rows: mobileTabLayout.rows.length,
      approval_cards: approvalQueue.length,
      screenshots: Object.fromEntries(Object.entries(screenshots).map(([key, value]) => [key, relative(value)])),
      page_errors: pageErrors,
      console_errors: consoleErrors,
    },
  };
  fs.mkdirSync(path.dirname(outputPath), { recursive: true });
  fs.writeFileSync(outputPath, `${JSON.stringify(result, null, 2)}\n`, "utf8");
  process.stdout.write(`${JSON.stringify(result, null, 2)}\n`);
} finally {
  await browser.close();
}
