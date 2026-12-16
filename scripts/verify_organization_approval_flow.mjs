import fs from "node:fs";
import path from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { chromium } from "@playwright/test";

const __dirname = fileURLToPath(new URL(".", import.meta.url));
const root = path.resolve(__dirname, "..");
const runtime = path.resolve(root, ".tmp-org-approval-e2e");
const docsDir = path.join(root, "docs");
const shotDir = path.join(docsDir, "assets");
const outputPath = path.join(docsDir, "organization_approval_e2e_20261216.json");
const port = 8766;
const baseUrl = `http://127.0.0.1:${port}`;
const python = process.env.PYTHON || path.join(root, ".venv", "Scripts", "python.exe");

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

function safeCleanRuntime() {
  const resolved = path.resolve(runtime);
  assert(
    resolved.startsWith(root + path.sep),
    `隔离运行目录不在项目内，拒绝清理: ${resolved}`,
  );
  fs.rmSync(resolved, { recursive: true, force: true });
}

safeCleanRuntime();
fs.mkdirSync(runtime, { recursive: true });
fs.mkdirSync(shotDir, { recursive: true });

const child = spawn(
  python,
  ["-m", "uvicorn", "api.main:app", "--host", "127.0.0.1", "--port", String(port)],
  {
    cwd: root,
    windowsHide: true,
    stdio: "ignore",
    env: {
      ...process.env,
      RAG_DATA_DIR: runtime,
      DB_PATH: path.join(runtime, "users.db"),
      LLM_BACKEND: "extractive",
      EMBEDDING_BACKEND: "onnx",
      ZHIGE_AUTH_MODE: "local",
      WEB_SEARCH_ENABLED: "false",
      RAG_WARMUP: "0",
      PYTHONUTF8: "1",
    },
  },
);

async function waitForServer() {
  const deadline = Date.now() + 40_000;
  let lastError = "";
  while (Date.now() < deadline) {
    if (child.exitCode !== null) {
      throw new Error(`隔离服务提前退出: ${child.exitCode}`);
    }
    try {
      const response = await fetch(`${baseUrl}/api/v1/organization`);
      if (response.ok) return;
      lastError = `HTTP ${response.status}`;
    } catch (error) {
      lastError = String(error);
    }
    await new Promise((resolve) => setTimeout(resolve, 400));
  }
  throw new Error(`隔离服务未启动: ${lastError}`);
}

async function requestJson(urlPath, options = {}) {
  const response = await fetch(`${baseUrl}${urlPath}`, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
  });
  const text = await response.text();
  if (!response.ok) {
    throw new Error(`请求失败 ${response.status} ${urlPath}: ${text.slice(0, 500)}`);
  }
  return text ? JSON.parse(text) : null;
}

async function selectTab(page, tab) {
  await page.locator(`[data-org-tab="${tab}"]`).click();
  await page.waitForFunction(
    (value) => document.querySelector(`[data-org-tab="${value}"]`)?.getAttribute("aria-selected") === "true",
    tab,
  );
}

function stopChild() {
  if (child.exitCode !== null) return;
  if (process.platform === "win32") {
    spawnSync("taskkill", ["/pid", String(child.pid), "/T", "/F"], {
      windowsHide: true,
      stdio: "ignore",
    });
  } else {
    child.kill("SIGTERM");
  }
}

const browser = await chromium.launch({ headless: true });
const context = await browser.newContext({
  viewport: { width: 1280, height: 900 },
  locale: "zh-CN",
  timezoneId: "Asia/Shanghai",
});
const page = await context.newPage();
const pageErrors = [];
const consoleErrors = [];
page.on("pageerror", (error) => pageErrors.push(error.stack || error.message));
page.on("console", (message) => {
  if (message.type() === "error") {
    consoleErrors.push(message.text());
  }
});

try {
  await waitForServer();
  const now = Date.now();
  const title = "清理过期客服问答并更新知识库";
  const created = await requestJson("/api/v1/decision-cases/intake", {
    method: "POST",
    body: JSON.stringify({
      source_event_id: `org-approval-e2e-${now}`,
      idempotency_key: `org-approval-e2e-${now}`,
      title,
      decision_type: "business_event",
      question: "是否批准下线 12 条过期 FAQ，并补充退换货时效的新口径？",
      event_summary: "客服团队近 7 天发现 12 条历史问答与现行政策冲突，人工坐席每天重复解释。",
      impact: "影响官网自助客服和人工坐席引用，不涉及付款、合同或对外承诺。",
      risk_level: "high",
      action_mode: "assisted",
      requires_approval: true,
      visibility: "private",
      source_channel: "event_api",
      sla_due_at: new Date(now - 3600_000).toISOString(),
      approval_chain: [
        { required_role: "editor", label: "客服负责人复核" },
        { required_role: "admin", label: "运营管理员终审" },
      ],
    }),
  });
  assert(created.status === "pending_review", "新案例未进入待审批");
  assert(created.current_approval_step === 0, "新案例审批步骤不是第 1 步");
  const caseId = created.id;

  await requestJson(`/api/v1/decision-cases/${encodeURIComponent(caseId)}`, {
    method: "PATCH",
    body: JSON.stringify({
      evidence: [
        {
          title: "客服知识库更新规范",
          quote: "第 4 条：过期口径须经负责人确认后下线。",
        },
        {
          title: "近 7 天工单抽样",
          quote: "相关重复咨询共 63 次，主要集中在退换货时效。",
        },
      ],
      recommendation: "分两批处理：先下线已确认冲突的 8 条 FAQ，再复核其余 4 条并同步更新坐席提示。",
      decision_basis: "现有证据足以确认口径冲突和重复咨询，但先分批可保留回看窗口。",
      note: "隔离验证案例准备",
    }),
  });

  const before = await requestJson("/api/v1/organization");
  assert(before.approval_queue.length === 1, `隔离初始待审批数不是 1: ${before.approval_queue.length}`);
  assert(before.summary.pending_approvals === 1, "隔离初始可处理审批数不是 1");

  await page.goto(`${baseUrl}/?mode=company`, { waitUntil: "domcontentloaded" });
  await page.locator(".org-shell").waitFor({ state: "visible", timeout: 30_000 });
  await selectTab(page, "approvals");
  await page.locator(".org-approval-card").waitFor({ state: "visible", timeout: 15_000 });
  assert(await page.locator(".org-approval-card").count() === 1, "页面待审批卡片数不是 1");
  assert((await page.locator(".org-approval-card").innerText()).includes(title), "页面未显示隔离审批事项");

  await page.locator(`[data-org-approval-case="${caseId}"]`).click();
  await page.locator("#org-approval-detail").waitFor({ state: "visible" });
  await page.waitForFunction(() => {
    const detail = document.querySelector("#org-approval-detail");
    return Boolean(detail && detail.innerText.includes("建议方案") && detail.innerText.includes("客服负责人复核"));
  });
  const detailText = await page.locator("#org-approval-detail").innerText();
  assert(detailText.includes("第 1 / 2 步"), "审批详情未显示第一步");
  assert(detailText.includes("客服负责人复核"), "审批详情缺少第一步名称");
  assert(detailText.includes("关键依据（2 条）"), "审批详情证据数量不正确");

  await page.locator('#org-approval-detail [data-org-review-preset="approve"]').click();
  const firstNote = await page.locator("#org-approval-detail [data-org-review-note]").inputValue();
  assert(firstNote.includes("同意"), "常用意见未填入第一步审批说明");
  const [firstReviewResponse] = await Promise.all([
    page.waitForResponse((response) => (
      response.url().endsWith(`/decision-cases/${caseId}/review`)
        && response.request().method() === "POST"
    )),
    page.locator('#org-approval-detail [data-org-case-action="approve"]').click(),
  ]);
  assert(firstReviewResponse.ok(), `第一步批准失败: ${firstReviewResponse.status()}`);
  const firstReview = await firstReviewResponse.json();
  assert(firstReview.status === "pending_review", "第一步后状态不是待审批");
  assert(firstReview.current_approval_step === 1, "第一步后未推进到第二步");

  await page.waitForFunction(() => {
    const detail = document.querySelector("#org-approval-detail");
    return Boolean(detail && detail.innerText.includes("第 2 / 2 步"));
  }, null, { timeout: 15_000 });
  await page.waitForFunction(() => {
    const input = document.querySelector("#org-approval-detail [data-org-review-note]");
    return Boolean(input && input.value === "");
  });
  const stepTwoText = await page.locator("#org-approval-detail").innerText();
  assert(stepTwoText.includes("运营管理员终审"), "第二步未显示运营管理员终审");
  await page.locator("#org-approval-detail").scrollIntoViewIfNeeded();
  await page.waitForTimeout(150);
  const stepTwoScreenshot = path.join(shotDir, "my_org_isolated_approval_step2_20261216.png");
  await page.screenshot({ path: stepTwoScreenshot });

  const [secondReviewResponse] = await Promise.all([
    page.waitForResponse((response) => (
      response.url().endsWith(`/decision-cases/${caseId}/review`)
        && response.request().method() === "POST"
    )),
    page.locator('#org-approval-detail [data-org-case-action="approve"]').click(),
  ]);
  assert(secondReviewResponse.ok(), `第二步批准失败: ${secondReviewResponse.status()}`);
  const secondReview = await secondReviewResponse.json();
  assert(secondReview.status === "approved", `两步批准后状态不是 approved: ${secondReview.status}`);
  assert(secondReview.current_approval_step === 1, "终审后审批步骤被意外改动");

  await page.waitForFunction(() => {
    const cards = document.querySelectorAll(".org-approval-card");
    const tab = document.querySelector('[data-org-tab="approvals"]');
    const count = tab?.querySelector(".org-tabs-count")?.textContent?.trim();
    const detail = document.querySelector("#org-approval-detail");
    return !detail && cards.length === 0 && count === "0";
  }, null, { timeout: 15_000 });
  const emptyText = await page.locator(".org-empty-state").innerText();
  assert(emptyText.includes("当前没有待审批事项"), "审批完成后未显示空队列说明");
  assert(
    (await page.locator("#org-tab-content").innerText()).includes("当前没有待审批事项"),
    "当前页未更新为空审批队列",
  );
  const finalScreenshot = path.join(shotDir, "my_org_isolated_approval_approved_20261216.png");
  await page.screenshot({ path: finalScreenshot });

  const after = await requestJson("/api/v1/organization");
  const detailAfter = await requestJson(`/api/v1/decision-cases/${encodeURIComponent(caseId)}`);
  assert(after.approval_queue.length === 0, "终审后接口队列仍有待审批事项");
  assert(after.summary.pending_approvals === 0, "终审后接口可处理审批数不为 0");
  assert(after.summary.pending_approval_items === 0, "终审后接口待审批总数不为 0");
  assert(detailAfter.status === "approved", "终审后案例详情状态不是 approved");
  const approvedSteps = (detailAfter.approvals || []).filter((item) => item.status === "approved");
  assert(approvedSteps.length >= 2, `两步审批未全部留下批准记录: ${approvedSteps.length}`);
  assert(pageErrors.length === 0, `页面运行错误: ${pageErrors.join(" | ")}`);
  assert(consoleErrors.length === 0, `浏览器控制台错误: ${consoleErrors.join(" | ")}`);

  const relative = (filePath) => path.relative(root, filePath).replaceAll("\\", "/");
  const result = {
    verified_at: new Date().toISOString(),
    isolated: true,
    database: ".tmp-org-approval-e2e/users.db（验证后清理）",
    case_title: title,
    flow: {
      initial_queue: before.approval_queue.length,
      after_step_1: {
        status: firstReview.status,
        current_approval_step: firstReview.current_approval_step,
        next_step_label: "运营管理员终审",
      },
      after_step_2: {
        status: detailAfter.status,
        approved_steps: approvedSteps.length,
        final_queue: after.approval_queue.length,
      },
    },
    ui: {
      initial_cards: 1,
      final_cards: await page.locator(".org-approval-card").count(),
      empty_state_verified: true,
      page_errors: pageErrors,
      console_errors: consoleErrors,
      screenshots: {
        step_two: relative(stepTwoScreenshot),
        approved: relative(finalScreenshot),
      },
    },
  };
  fs.writeFileSync(outputPath, `${JSON.stringify(result, null, 2)}\n`, "utf8");
  process.stdout.write(`${JSON.stringify(result, null, 2)}\n`);
} finally {
  await browser.close();
  stopChild();
  await new Promise((resolve) => setTimeout(resolve, 500));
  safeCleanRuntime();
}
