class ChatApp {
    constructor() {
        this.ws = null;
        this.agentWs = null;
        this.connected = false;
        this.isStreaming = false;
        this.activeRequestId = null;
        this.activeSocket = null;
        this.topK = 8;
        this.directMode = false;
        this.agentMode = false;
        this.companyMode = false;
        this.teamMode = false;
        this.modeInitialized = false;
        this.teamAbortController = null;
        this.currentKb = null;
        this.knowledgeBases = [];
        this.agents = [];
        this.activeAgent = null;
        this.mcpServers = [];
        this.connectors = [];
        this.pendingAgentPersist = null;
        this.currentSession = null;
        this.sessions = [];
        this.currentSources = [];
        this.lastUserQuery = "";
        this.citationSequence = 0;
        this.documents = [];
        this.ingestJobs = [];
        this.tasksTimer = null;
        this.searchHits = [];
        this.searchConflicts = [];
        this.webSearchResults = [];
        this.searchAllKbs = false;
        this.searchSequence = 0;
        this.searchTimer = null;
        this.reconnectTimer = null;
        this.authStatus = null;
        this.currentUser = null;
        this.authGateActive = false;
        this.appBootstrapped = false;
        this.onboarding = null;
        this.currentVerification = null;
        this.currentTimings = {};
        this.completedRequestId = null;
        this.lastAssistantMessage = null;
        this.feedbackContext = null;
        this.agentTemplates = [];
        this.agentEditorFromOrganization = false;
        this.adminTab = "overview";
        this.adminTeamData = null;
        this.evaluationResult = null;
        this.pendingUploadFiles = [];
        this.versionDocuments = [];
        this.currentVersionDocument = null;
        this.currentVersions = [];
        this.governanceReminders = [];
        this.governanceDetail = null;
        this.decisionData = null;
        this.orgOverview = null;
        this.orgLoading = false;
        this.orgError = "";
        this.orgTab = "employees";
        this.orgEmployeeQuery = "";
        this.orgDepartmentFilter = "all";
        this.orgEmployeeStatus = "all";
        this.orgRunQuery = "";
        this.orgRunFilter = "all";
        this.orgDetailPaneOpen = false;
        this.orgReviewNote = "";
        this.orgSelectedRunId = null;
        this.orgRun = null;
        this.orgCase = null;
        this.orgApprovalCaseId = null;
        this.orgApprovalCase = null;
        this.orgApprovalCaseError = "";
        this.orgApprovalCaseLoading = false;
        this.orgApprovalCaseCanReview = false;
        this.orgRunError = "";
        this.orgPollTimer = null;
        this.orgPollRunId = null;
        this.orgRiskLevel = "medium";
        this.orgRequiresApproval = true;
        this.orgSubmitting = false;
        this.el = {};
        this.capabilities = null;
        this.aclTemplates = [];
        this.init();
    }

    async init() {
        this.cacheElements();
        this.bindEvents();
        this.updateShortcutLabel();
        try {
            if (!(await this.ensureAuthenticated())) return;
            await this.bootstrap();
        } catch (error) {
            this.showAlert(`启动失败：${error.message}`, "error");
        }
    }

    cacheElements() {
        const ids = [
            "app-layout", "messages", "chat-input", "send-btn", "stop-btn", "composer", "status",
            "current-kb-name", "kb-meta", "kb-list", "session-list", "file-input",
            "mode-btn", "mode-menu", "mode-label", "search-modal", "search-input", "search-results",
            "search-all-kbs", "search-scope-label",
            "export-btn",
            "import-modal", "import-form", "import-url-input", "import-url-submit",
            "web-search-form", "web-search-input", "web-search-engine", "web-search-submit",
            "web-search-status", "web-search-toolbar", "web-search-count", "web-search-results",
            "web-search-select-all", "web-search-clear", "web-import-selected",
            "modal", "modal-title", "modal-body", "docs-modal", "docs-content", "docs-filter",
            "docs-kb-name", "docs-refresh", "docs-back", "docs-btn", "docs-source-filter", "settings-modal",
            "settings-result", "settings-save", "settings-reset", "llm-backend", "llm-remote",
            "llm-base-url", "llm-model", "llm-api-key", "llm-test", "emb-backend", "emb-remote",
            "emb-base-url", "emb-model", "emb-api-key", "emb-test", "upload-btn", "url-btn",
            "settings-btn", "new-kb-btn", "new-session-btn", "search-btn", "sidebar",
            "sidebar-open", "sidebar-close", "sidebar-backdrop", "drop-overlay",
            "ingest-status", "ingest-status-text", "ingest-progress",
            "citation-panel", "citation-title", "citation-source", "citation-close", "citation-content",
            "tasks-btn", "tasks-modal", "tasks-content",
            "versions-btn", "versions-modal", "versions-content", "versions-subtitle",
            "governance-btn", "governance-badge", "governance-modal", "governance-content",
            "governance-subtitle",
            "upload-options-modal", "upload-options-form", "upload-file-summary",
            "upload-change-note", "upload-require-review", "upload-options-submit",
            "upload-acl-template", "answer-mode-note",
            "vision-enabled", "vision-fields", "vision-base-url", "vision-model", "vision-api-key",
            "agents-modal", "agents-list-view", "agents-list", "agent-new", "agent-form",
            "agent-id", "agent-name", "agent-kb", "agent-instructions", "agent-tools",
            "agent-role-code", "agent-department", "agent-status", "agent-scope", "agent-sla",
            "agent-budget", "agent-shift", "agent-escalation",
            "agent-form-result", "agent-delete", "agent-cancel", "agent-save",
            "mcp-open", "mcp-modal", "mcp-servers-list", "mcp-form", "mcp-name",
            "mcp-command", "mcp-args", "mcp-form-result",
            "auth-gate", "auth-login-form", "auth-login", "auth-password", "auth-login-result",
            "auth-bootstrap-form", "auth-bootstrap-name", "auth-bootstrap-email",
            "auth-bootstrap-password", "auth-bootstrap-token", "auth-bootstrap-token-row",
            "auth-bootstrap-result", "feedback-modal", "feedback-form", "feedback-type",
            "auth-oidc-login",
            "feedback-correction", "feedback-citation", "feedback-missing", "feedback-result",
            "feedback-submit", "admin-modal", "admin-tabs", "admin-content", "admin-open",
            "team-logout", "account-summary",
            "connectors-open", "connectors-modal", "connectors-list", "connector-form",
            "connector-id", "connector-name", "connector-kind", "connector-kb",
            "connector-config", "connector-enabled", "connector-form-result",
            "connector-reset", "connector-save",
            "decision-btn", "decisions-modal", "decisions-content",
            "organization-workspace", "organization-btn",
        ];
        ids.forEach((id) => { this.el[id] = document.getElementById(id); });
    }

    bindEvents() {
        document.querySelectorAll("[data-upload]").forEach((button) => {
            button.addEventListener("click", () => this.el["file-input"].click());
        });
        document.querySelectorAll("[data-import-url]").forEach((button) => {
            button.addEventListener("click", () => this.openImport());
        });
        document.querySelectorAll("[data-search]").forEach((button) => {
            button.addEventListener("click", () => this.openSearch());
        });

        this.el["file-input"]?.addEventListener("change", (event) => {
            this.openUploadOptions(event.target.files);
            event.target.value = "";
        });
        this.el["upload-btn"]?.addEventListener("click", () => this.el["file-input"].click());
        this.el["url-btn"]?.addEventListener("click", () => this.openImport());
        this.el["new-kb-btn"]?.addEventListener("click", () => this.promptNewKb());
        this.el["new-session-btn"]?.addEventListener("click", () => this.newSession());
        this.el["export-btn"]?.addEventListener("click", () => this.exportSession());
        this.el["search-btn"]?.addEventListener("click", () => this.openSearch());
        this.el["docs-btn"]?.addEventListener("click", () => this.openDocs());
        this.el["tasks-btn"]?.addEventListener("click", () => this.openTasks());
        this.el["versions-btn"]?.addEventListener("click", () => this.openVersions());
        this.el["governance-btn"]?.addEventListener("click", () => this.openGovernance());
        this.el["settings-btn"]?.addEventListener("click", () => this.openSettings());
        this.el["agent-new"]?.addEventListener("click", () => this.startAgentEditor());
        this.el["agent-cancel"]?.addEventListener("click", () => this.showAgentsList());
        this.el["agent-delete"]?.addEventListener("click", () => this.deleteAgent());
        this.el["agent-form"]?.addEventListener("submit", (event) => {
            event.preventDefault();
            this.saveAgent();
        });
        this.el["agent-kb"]?.addEventListener("change", () => this.loadAgentToolOptions());
        this.el["mcp-open"]?.addEventListener("click", () => this.openMcpServers());
        this.el["mcp-form"]?.addEventListener("submit", (event) => {
            event.preventDefault();
            this.createMcpServer();
        });
        this.el["auth-login-form"]?.addEventListener("submit", (event) => {
            event.preventDefault();
            this.loginTeam();
        });
        this.el["auth-bootstrap-form"]?.addEventListener("submit", (event) => {
            event.preventDefault();
            this.bootstrapTeam();
        });
        this.el["feedback-form"]?.addEventListener("submit", (event) => {
            event.preventDefault();
            this.submitNotHelpfulFeedback();
        });
        this.el["admin-open"]?.addEventListener("click", () => this.openAdmin());
        this.el["connectors-open"]?.addEventListener("click", () => this.openConnectors());
        this.el["decision-btn"]?.addEventListener("click", () => this.openDecisions());
        this.el["organization-btn"]?.addEventListener("click", () => {
            this.modeInitialized = true;
            this.setConversationMode("company");
            this.syncUrl();
            this.setSidebarOpen(false);
        });
        this.el["organization-workspace"]?.addEventListener("click", (event) => {
            this.handleOrganizationWorkspaceClick(event);
        });
        this.el["organization-workspace"]?.addEventListener("change", (event) => {
            const target = event.target;
            if (!(target instanceof HTMLElement)) return;
            if (target.matches("[data-org-risk]")) {
                this.orgRiskLevel = target.value || "medium";
            } else if (target.matches("[data-org-requires-approval]")) {
                this.orgRequiresApproval = target.checked;
            } else if (target.matches("[data-org-employee-department]")) {
                this.orgDepartmentFilter = target.value || "all";
                this.updateOrganizationEmployeeResults();
            } else if (target.matches("[data-org-employee-status]")) {
                this.orgEmployeeStatus = target.value || "all";
                this.updateOrganizationEmployeeResults();
            } else if (target.matches("[data-org-run-filter]")) {
                this.orgRunFilter = target.value || "all";
                this.replaceOrganizationRunPanels();
            }
        });
        this.el["organization-workspace"]?.addEventListener("input", (event) => {
            const target = event.target;
            if (!(target instanceof HTMLElement)) return;
            if (target.matches("[data-org-employee-search]")) {
                this.orgEmployeeQuery = target.value || "";
                this.updateOrganizationEmployeeResults();
            } else if (target.matches("[data-org-run-search]")) {
                this.orgRunQuery = target.value || "";
                this.replaceOrganizationRunPanels();
            } else if (target.matches("[data-org-review-note]")) {
                this.orgReviewNote = target.value || "";
            }
        });
        this.el["connector-kind"]?.addEventListener("change", () => this.fillConnectorTemplate());
        this.el["connector-reset"]?.addEventListener("click", () => this.resetConnectorForm());
        this.el["connector-form"]?.addEventListener("submit", (event) => {
            event.preventDefault();
            this.saveConnector();
        });
        this.el["team-logout"]?.addEventListener("click", () => this.logoutTeam());
        this.el["admin-tabs"]?.querySelectorAll("[data-admin-tab]").forEach((button) => {
            button.addEventListener("click", () => this.openAdminTab(button.dataset.adminTab));
        });
        document.querySelectorAll("[data-modal-cancel]").forEach((button) => {
            button.addEventListener("click", () => this.closeAllModals());
        });

        this.el["composer"]?.addEventListener("submit", (event) => {
            event.preventDefault();
            this.sendMessage();
        });
        this.el["stop-btn"]?.addEventListener("click", () => this.stopStreaming());
        this.el["chat-input"]?.addEventListener("input", () => this.resizeComposer());
        this.el["chat-input"]?.addEventListener("keydown", (event) => {
            if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
                event.preventDefault();
                this.sendMessage();
            }
        });

        this.el["mode-btn"]?.addEventListener("click", () => this.toggleModeMenu());
        this.el["mode-menu"]?.querySelectorAll("[data-mode]").forEach((button) => {
            button.addEventListener("click", () => {
                this.chooseConversationMode(button.dataset.mode);
                this.closeModeMenu();
                this.el["mode-btn"].focus();
            });
        });

        this.el["search-input"]?.addEventListener("input", () => this.scheduleSearch());
        this.el["search-all-kbs"]?.addEventListener("change", () => {
            this.searchAllKbs = Boolean(this.el["search-all-kbs"].checked);
            this.updateSearchScope();
            const query = this.el["search-input"].value.trim();
            if (query.length >= 2) this.runSearch(query);
        });
        this.el["upload-options-form"]?.addEventListener("submit", (event) => {
            event.preventDefault();
            this.submitUploadOptions();
        });
        this.el["vision-enabled"]?.addEventListener("change", () => this.syncVisionFields());
        this.el["import-form"]?.addEventListener("submit", (event) => {
            event.preventDefault();
            this.importUrl(this.el["import-url-input"].value.trim());
        });
        this.el["web-search-form"]?.addEventListener("submit", (event) => {
            event.preventDefault();
            this.searchWebResources();
        });
        this.el["web-search-select-all"]?.addEventListener("click", () => this.selectAllWebResults(true));
        this.el["web-search-clear"]?.addEventListener("click", () => this.selectAllWebResults(false));
        this.el["web-import-selected"]?.addEventListener("click", () => this.importSelectedWebResults());
        this.el["web-search-results"]?.addEventListener("change", (event) => {
            if (event.target.matches("[data-web-result]")) this.updateWebSelection();
        });
        this.el["docs-refresh"]?.addEventListener("click", () => this.loadDocs());
        this.el["docs-back"]?.addEventListener("click", () => this.loadDocs());
        this.el["docs-filter"]?.addEventListener("input", () => this.renderDocs(this.documents));
        this.el["docs-source-filter"]?.addEventListener("change", () => this.renderDocs(this.documents));
        this.el["citation-close"]?.addEventListener("click", () => this.closeCitation());

        ["llm", "emb"].forEach((kind) => {
            document.getElementById(`${kind}-backend`)?.addEventListener("change", () => this.syncRemoteFields(kind));
            document.getElementById(`${kind}-test`)?.addEventListener("click", () => this.testModel(kind));
            document.getElementById(`${kind}-fetch-models`)?.addEventListener("click", () => this.fetchModels(kind));
        });
        this.el["settings-save"]?.addEventListener("click", () => this.saveSettings());
        this.el["settings-reset"]?.addEventListener("click", () => this.resetSettings());

        this.el["sidebar-open"]?.addEventListener("click", () => this.setSidebarOpen(true));
        this.el["sidebar-close"]?.addEventListener("click", () => this.setSidebarOpen(false));
        this.el["sidebar-backdrop"]?.addEventListener("click", () => this.setSidebarOpen(false));

        document.addEventListener("click", (event) => {
            if (event.target.classList.contains("modal")) this.closeAllModals();
            if (event.target.closest(".modal-close")) this.closeAllModals();
            if (!event.target.closest(".mode-control")) this.closeModeMenu();
        });

        document.addEventListener("keydown", (event) => {
            const modifier = event.metaKey || event.ctrlKey;
            if (modifier && event.key.toLowerCase() === "k") {
                event.preventDefault();
                this.openSearch();
            } else if (modifier && event.key.toLowerCase() === "n") {
                event.preventDefault();
                this.newSession();
            } else if (event.key === "Escape") {
                if (document.querySelector(".modal.active")) this.closeAllModals();
                else if (!this.el["citation-panel"].hidden) this.closeCitation();
                else this.setSidebarOpen(false);
            }
        });

        let dragDepth = 0;
        window.addEventListener("dragenter", (event) => {
            if (!this.hasFiles(event)) return;
            event.preventDefault();
            dragDepth += 1;
            document.body.classList.add("is-dragging");
        });
        window.addEventListener("dragover", (event) => {
            if (!this.hasFiles(event)) return;
            event.preventDefault();
            event.dataTransfer.dropEffect = "copy";
        });
        window.addEventListener("dragleave", (event) => {
            if (!this.hasFiles(event)) return;
            dragDepth = Math.max(0, dragDepth - 1);
            if (!dragDepth) document.body.classList.remove("is-dragging");
        });
        window.addEventListener("drop", (event) => {
            if (!this.hasFiles(event)) return;
            event.preventDefault();
            dragDepth = 0;
            document.body.classList.remove("is-dragging");
            this.openUploadOptions(event.dataTransfer.files);
        });
    }

    hasFiles(event) {
        return Array.from(event.dataTransfer?.types || []).includes("Files");
    }

    updateShortcutLabel() {
        const label = this.el["search-btn"]?.querySelector("kbd");
        if (label && !/Mac|iPhone|iPad/.test(navigator.platform)) label.textContent = "Ctrl K";
    }

    async api(path, { method = "GET", body = null, raw = false, signal = null } = {}) {
        const headers = {};
        if (body && !raw) headers["Content-Type"] = "application/json";
        const response = await fetch(`/api/v1${path}`, {
            method,
            headers,
            signal,
            body: body ? (raw ? body : JSON.stringify(body)) : undefined,
        });
        const text = await response.text();
        let data = null;
        try { data = text ? JSON.parse(text) : null; } catch { data = text; }
        if (!response.ok) {
            const detail = data && (data.detail || data.message || data.error);
            if (response.status === 401 && this.authStatus?.team_mode && !String(path).startsWith("/team/")) {
                this.showAuthGate();
            }
            throw new Error(typeof detail === "string" ? detail : (detail ? JSON.stringify(detail) : text || `HTTP ${response.status}`));
        }
        return data;
    }

    async ensureAuthenticated() {
        this.authStatus = await this.api("/team/status");
        if (this.authStatus.team_mode && !this.authStatus.authenticated) {
            this.showAuthGate();
            return false;
        }
        try {
            const me = await this.api("/team/me");
            this.currentUser = me.user || null;
        } catch {
            this.currentUser = this.authStatus.user || null;
        }
        this.renderAccountState();
        return true;
    }

    showAuthGate() {
        if (!this.authStatus?.team_mode) return;
        this.authGateActive = true;
        clearTimeout(this.reconnectTimer);
        this.ws?.close();
        this.agentWs?.close();
        this.el["app-layout"].hidden = true;
        this.el["auth-gate"].hidden = false;
        const bootstrap = Boolean(this.authStatus.bootstrap_available);
        this.el["auth-login-form"].hidden = bootstrap;
        this.el["auth-bootstrap-form"].hidden = !bootstrap;
        this.el["auth-bootstrap-token-row"].hidden = !this.authStatus.bootstrap_token_required;
        this.api("/auth/oidc/capabilities").then((data) => {
            if (this.el["auth-oidc-login"]) this.el["auth-oidc-login"].hidden = !data.enabled;
        }).catch(() => {
            if (this.el["auth-oidc-login"]) this.el["auth-oidc-login"].hidden = true;
        });
        requestAnimationFrame(() => {
            (bootstrap ? this.el["auth-bootstrap-name"] : this.el["auth-login"]).focus();
        });
    }

    async finishTeamLogin(user) {
        this.currentUser = user || null;
        this.authStatus = { ...(this.authStatus || {}), authenticated: true, bootstrap_available: false, user: user || null };
        this.authGateActive = false;
        this.el["auth-gate"].hidden = true;
        this.renderAccountState();
        this.appBootstrapped = false;
        this.currentKb = null;
        this.currentSession = null;
        this.knowledgeBases = [];
        this.sessions = [];
        this.agents = [];
        this.currentUser = user || null;
        await this.bootstrap();
    }

    async loginTeam() {
        this.el["auth-login-result"].textContent = "正在验证";
        try {
            const result = await this.api("/team/login", {
                method: "POST",
                body: { login: this.el["auth-login"].value.trim(), password: this.el["auth-password"].value },
            });
            this.el["auth-password"].value = "";
            await this.finishTeamLogin(result.user);
        } catch (error) {
            this.el["auth-login-result"].textContent = error.message;
        }
    }

    async bootstrapTeam() {
        this.el["auth-bootstrap-result"].textContent = "正在创建管理员";
        try {
            const result = await this.api("/team/bootstrap", {
                method: "POST",
                body: {
                    username: this.el["auth-bootstrap-name"].value.trim(),
                    email: this.el["auth-bootstrap-email"].value.trim(),
                    password: this.el["auth-bootstrap-password"].value,
                    bootstrap_token: this.el["auth-bootstrap-token"].value,
                },
            });
            this.el["auth-bootstrap-password"].value = "";
            await this.finishTeamLogin(result.user);
        } catch (error) {
            this.el["auth-bootstrap-result"].textContent = error.message;
        }
    }

    async logoutTeam() {
        try { await this.api("/team/logout", { method: "POST" }); } catch {}
        this.currentUser = null;
        this.authStatus = { ...(this.authStatus || {}), authenticated: false };
        this.showAuthGate();
    }

    renderAccountState() {
        const team = Boolean(this.authStatus?.team_mode);
        const role = this.currentUser?.role || (team ? "viewer" : "admin");
        const name = this.currentUser?.username || (team ? "未登录" : "本地工作空间");
        if (this.el["account-summary"]) this.el["account-summary"].textContent = `${name} · ${role === "admin" ? "管理员" : role === "editor" ? "编辑者" : "成员"}`;
        if (this.el["admin-open"]) this.el["admin-open"].hidden = role !== "admin";
        if (this.el["team-logout"]) this.el["team-logout"].hidden = !team;
    }

    async bootstrap() {
        this.el["app-layout"].hidden = false;
        this.appBootstrapped = true;
        await this.loadDefaults();
        await this.loadCapabilities();
        await this.loadKnowledgeBases();
        await this.loadOnboarding();
        await this.loadAgents();
        await this.loadSessions();
        this.refreshGovernanceBadge();
        await this.restoreSessionFromUrl();
        if (this.urlState().mode === "company") {
            this.modeInitialized = true;
            this.setConversationMode("company");
            this.syncUrl();
        }
        this.connectWebSocket();
        this.el["chat-input"].focus();
        const params = new URLSearchParams(window.location.search);
        if (params.get("docs") === "1") this.openDocs();
    }

    async loadDefaults() {
        try {
            const defaults = await this.api("/config/defaults");
            if (Number.isFinite(defaults?.top_k) && defaults.top_k > 0) this.topK = defaults.top_k;
        } catch {
            // The configured frontend default remains usable when this endpoint is unavailable.
        }
    }

    async loadCapabilities() {
        try {
            this.capabilities = await this.api("/system/capabilities");
            this.renderCapabilityNotice();
        } catch {
            this.capabilities = null;
        }
    }

    renderCapabilityNotice() {
        const answer = this.capabilities?.answer;
        const note = this.el["answer-mode-note"];
        if (!answer || !note) return;
        note.textContent = `${answer.notice} ${this.deploymentNotice()}`;
    }

    deploymentNotice() {
        const deployment = this.capabilities?.deployment;
        const topology = deployment?.topology === "single-node" ? "单节点" : (deployment?.topology || "单节点");
        return deployment?.ha_supported
            ? "当前部署支持高可用。"
            : `当前为${topology}部署，升级需要短暂停机，不支持多副本或横向扩容。`;
    }

    updateBackendNotice() {
        const note = this.el["answer-mode-note"];
        if (!note) return;
        const backend = this.el["llm-backend"]?.value || "extractive";
        if (backend === "extractive") {
            note.textContent = `原文摘录模式只返回可核验的资料片段，不执行文章级总结、改写或开放式写作。 ${this.deploymentNotice()}`;
        } else if (backend === "openai") {
            note.textContent = `兼容 API 会增加按量计费与生成延迟；问题和检索上下文会发送到所配置的远程服务。 ${this.deploymentNotice()}`;
        } else {
            note.textContent = `生成式模式会启用文章总结、改写和开放式写作，并增加本地或私有网络模型的加载与生成延迟。 ${this.deploymentNotice()}`;
        }
    }

    async loadOnboarding() {
        try {
            this.onboarding = await this.api("/onboarding");
        } catch {
            this.onboarding = null;
        }
        if (!this.currentSession) this.clearMessages();
    }

    onboardingExamples() {
        if (Array.isArray(this.onboarding?.examples) && this.onboarding.examples.length) {
            return this.onboarding.examples;
        }
        return [
            {
                label: "制度与流程",
                title: "查清具体标准和时限",
                question: "2026 版制度下，一线城市住宿标准和报销时限分别是什么？",
                hint: "定位到制度条款并附原文",
            },
            {
                label: "合同与审批",
                title: "确认多级审批责任",
                question: "超过 50 万元的合同需要哪些角色审批？",
                hint: "汇总审批角色并标注依据",
            },
            {
                label: "产品与安全",
                title: "看懂系统如何保证可信",
                question: "知阁如何让回答可追溯？",
                hint: "从产品机制资料中提取答案",
            },
            {
                label: "可信边界",
                title: "没有资料时明确拒答",
                question: "公司年会的抽奖一等奖是什么？",
                hint: "验证系统不会编造答案",
                tone: "boundary",
            },
        ];
    }

    welcomeMarkup() {
        const ready = Boolean(this.onboarding?.ready);
        const examples = this.onboardingExamples();
        const cards = examples.map((item) => `
            <button class="welcome-question ${item.tone === "boundary" ? "is-boundary" : ""}"
                    type="button" data-sample-question="${this.esc(item.question)}">
                <span class="welcome-question-top">
                    <span class="welcome-question-label">${this.esc(item.label || "示例问题")}</span>
                    <span class="welcome-question-try">试问</span>
                </span>
                <strong>${this.esc(item.title || item.question)}</strong>
                <span class="welcome-question-prompt">${this.esc(item.question)}</span>
                <small>${this.esc(item.hint || "查看答案与引用依据")}</small>
            </button>`).join("");
        return `
            <div class="empty-state welcome-overview" id="welcome-state">
                <section class="welcome-hero" aria-labelledby="welcome-title">
                    <div class="welcome-copy">
                        <p class="welcome-eyebrow">企业知识库问答</p>
                        <h2 id="welcome-title">公司资料，问一句就有答案</h2>
                        <p class="welcome-lead">制度、合同、产品与运营资料都能问。关键结论附原文出处，资料不足时直接拒答。</p>
                        <div class="welcome-scopes" aria-label="适用场景">
                            <span>制度流程</span><span>合同审批</span><span>产品知识</span><span>团队协作</span>
                        </div>
                    </div>
                    <div class="welcome-start">
                        <button class="welcome-primary" type="button" data-demo-experience>
                            <span>${ready ? "继续体验示例问答" : "看一次真实问答"}</span>
                            <small>${ready ? "四篇资料已就绪，直接提问" : "自动载入四篇示例资料"}</small>
                        </button>
                        <button class="welcome-upload" type="button" data-upload>
                            <span>换成我的资料</span>
                            <small>PDF · Word · Excel · 网页</small>
                        </button>
                    </div>
                </section>
                <section class="welcome-question-section" aria-labelledby="welcome-examples-title">
                    <div class="welcome-section-head">
                        <div>
                            <h3 id="welcome-examples-title">可以这样问</h3>
                            <p>点一个问题，直接看回答和依据</p>
                        </div>
                        <span>${examples.length} 种能力</span>
                    </div>
                    <div class="welcome-question-grid">${cards}</div>
                </section>
                <div class="welcome-proof" aria-label="产品能力概览">
                    <span><strong>答案可核验</strong>点击引用回到原文</span>
                    <span><strong>边界可感知</strong>没有依据就明确拒答</span>
                    <span><strong>越用越准确</strong>差评进入评估与治理</span>
                </div>
            </div>`;
    }

    bindWelcomeActions() {
        this.el.messages.querySelectorAll("[data-upload]").forEach((button) => {
            button.addEventListener("click", () => this.el["file-input"].click());
        });
        this.el.messages.querySelectorAll("[data-import-url]").forEach((button) => {
            button.addEventListener("click", () => this.openImport());
        });
        this.el.messages.querySelectorAll("[data-search]").forEach((button) => {
            button.addEventListener("click", () => this.openSearch());
        });
        this.el.messages.querySelectorAll("[data-demo-experience]").forEach((button) => {
            button.addEventListener("click", () => {
                const first = this.onboardingExamples()[0]?.question;
                this.askSample(first);
            });
        });
        this.el.messages.querySelectorAll("[data-sample-question]").forEach((button) => {
            button.addEventListener("click", () => this.askSample(button.dataset.sampleQuestion));
        });
    }

    async loadDemo() {
        const buttons = this.el.messages.querySelectorAll("[data-demo], [data-demo-experience]");
        buttons.forEach((button) => { button.disabled = true; });
        try {
            const result = await this.api("/onboarding/demo", { method: "POST" });
            this.onboarding = result;
            await this.loadKnowledgeBases();
            const kbId = result.kb?.id || result.demo_kb_id;
            if (kbId) await this.selectKb(kbId);
            this.showAlert(`示例库已就绪 · ${result.chunks || 0} 个可检索分块`);
        } catch (error) {
            this.showAlert(`载入示例失败：${error.message}`, "error");
        } finally {
            buttons.forEach((button) => { button.disabled = false; });
        }
    }

    async askSample(question) {
        if (!question) return;
        if (!this.onboarding?.ready) {
            await this.loadDemo();
        } else if (this.onboarding?.demo_kb_id && this.currentKb?.id !== this.onboarding.demo_kb_id) {
            await this.selectKb(this.onboarding.demo_kb_id);
        }
        await this.sendMessage(question);
    }

    urlState() {
        const params = new URLSearchParams(window.location.search);
        return {
            kbId: params.get("kb"),
            sessionId: params.get("session"),
            mode: params.get("mode"),
        };
    }

    syncUrl() {
        const url = new URL(window.location.href);
        if (this.currentKb?.id) url.searchParams.set("kb", this.currentKb.id);
        else url.searchParams.delete("kb");
        if (this.currentSession?.id) url.searchParams.set("session", this.currentSession.id);
        else url.searchParams.delete("session");
        if (this.companyMode) url.searchParams.set("mode", "company");
        else if (url.searchParams.get("mode") === "company") url.searchParams.delete("mode");
        window.history.replaceState(null, "", url);
    }

    async restoreSessionFromUrl() {
        const state = this.urlState();
        if (!state.sessionId || state.mode === "company" || this.companyMode) return;
        const session = this.sessions.find((item) => item.id === state.sessionId);
        if (session) await this.openSession(session.id, { syncUrl: false });
    }

    async loadKnowledgeBases() {
        const data = await this.api("/kb");
        this.knowledgeBases = data.knowledge_bases || [];
        const preferredId = this.currentKb?.id || this.urlState().kbId;
        this.currentKb = this.knowledgeBases.find((kb) => kb.id === preferredId)
            || this.knowledgeBases.find((kb) => kb.is_default)
            || this.knowledgeBases[0]
            || null;
        this.renderKnowledgeBases();
        this.renderCurrentKb();
    }

    renderKnowledgeBases() {
        const list = this.el["kb-list"];
        if (!list) return;
        if (!this.knowledgeBases.length) {
            list.innerHTML = '<li class="list-empty">暂无知识库</li>';
            return;
        }
        list.innerHTML = this.knowledgeBases.map((kb) => `
            <li class="list-item ${this.currentKb?.id === kb.id ? "active" : ""}" data-kb-row="${this.esc(kb.id)}">
                <button class="item-select" type="button" data-kb="${this.esc(kb.id)}"
                        ${this.currentKb?.id === kb.id ? 'aria-current="true"' : ""}>
                    <span class="item-main">${this.esc(kb.name)}</span>
                    <span class="item-meta">${Number(kb.doc_count || 0)}</span>
                </button>
                ${kb.is_default ? "" : `<button class="item-del" data-del-kb="${this.esc(kb.id)}" aria-label="删除知识库" type="button">×</button>`}
            </li>
        `).join("");

        list.querySelectorAll("[data-kb]").forEach((button) => {
            button.addEventListener("click", () => this.selectKb(button.dataset.kb));
        });
        list.querySelectorAll("[data-del-kb]").forEach((button) => {
            button.addEventListener("click", () => this.deleteKb(button.dataset.delKb));
        });
    }

    renderCurrentKb() {
        if (!this.currentKb) return;
        this.el["current-kb-name"].textContent = this.currentKb.name;
        this.el["kb-meta"].textContent = `${Number(this.currentKb.doc_count || 0)} 文档 · ${Number(this.currentKb.chunk_count || 0)} 分块`;
    }

    async selectKb(kbId) {
        const kb = this.knowledgeBases.find((item) => item.id === kbId);
        if (!kb) return;
        this.currentKb = kb;
        this.modeInitialized = true;
        this.setConversationMode("knowledge");
        this.currentSession = null;
        this.renderKnowledgeBases();
        this.renderCurrentKb();
        this.clearMessages();
        this.syncUrl();
        this.setSidebarOpen(false);
        await this.loadSessions();
    }

    async promptNewKb() {
        const name = prompt("知识库名称");
        if (!name?.trim()) return;
        try {
            const kb = await this.api("/kb", { method: "POST", body: { name: name.trim(), description: "" } });
            await this.loadKnowledgeBases();
            if (kb?.id) await this.selectKb(kb.id);
        } catch (error) {
            this.showAlert(`创建失败：${error.message}`, "error");
        }
    }

    async deleteKb(kbId) {
        const kb = this.knowledgeBases.find((item) => item.id === kbId);
        if (!kb || !confirm(`删除「${kb.name}」及其中的资料？`)) return;
        try {
            await this.api(`/kb/${kbId}`, { method: "DELETE" });
            if (this.activeAgent?.kb_id === kbId) this.activeAgent = null;
            if (this.currentKb?.id === kbId) this.currentKb = null;
            this.currentSession = null;
            await this.loadKnowledgeBases();
            await this.loadAgents();
            await this.loadSessions();
            this.setConversationMode("knowledge");
            this.clearMessages();
            this.syncUrl();
        } catch (error) {
            this.showAlert(`删除失败：${error.message}`, "error");
        }
    }

    async loadSessions() {
        if (!this.currentKb) {
            this.sessions = [];
            this.renderSessions();
            return;
        }
        try {
            const data = await this.api(`/sessions?kb_id=${encodeURIComponent(this.currentKb.id)}`);
            this.sessions = data.sessions || [];
            if (this.currentSession) {
                this.currentSession = this.sessions.find((item) => item.id === this.currentSession.id) || this.currentSession;
            }
        } catch {
            this.sessions = [];
        }
        this.renderSessions();
    }

    renderSessions() {
        const list = this.el["session-list"];
        this.syncExportButton();
        if (!list) return;
        if (!this.sessions.length) {
            list.innerHTML = '<li class="list-empty">还没有对话</li>';
            return;
        }
        const groups = new Map();
        this.sessions.forEach((session) => {
            const label = this.sessionGroup(session.last_message_at || session.created_at);
            if (!groups.has(label)) groups.set(label, []);
            groups.get(label).push(session);
        });
        list.innerHTML = Array.from(groups).map(([label, sessions]) => `
            <li class="session-group-label" aria-hidden="true">${this.esc(label)}</li>
            ${sessions.map((session) => {
                const timeLabel = this.sessionTime(session.last_message_at || session.created_at);
                return `
            <li class="list-item ${this.currentSession?.id === session.id ? "active" : ""}" data-session-row="${this.esc(session.id)}">
                <button class="item-select" type="button" data-session="${this.esc(session.id)}"
                        title="${this.esc(session.preview || session.title)}"
                        aria-label="${this.esc(session.title || "新对话")}"
                        ${this.currentSession?.id === session.id ? 'aria-current="true"' : ""}>
                    <span class="item-main">${this.esc(session.title || "新对话")}</span>
                    ${timeLabel ? `<span class="item-meta">${this.esc(timeLabel)}</span>` : ""}
                </button>
                <button class="item-ren" data-ren="${this.esc(session.id)}" aria-label="重命名" type="button">✎</button>
                <button class="item-del" data-del-session="${this.esc(session.id)}" aria-label="删除" type="button">×</button>
            </li>
            `;
            }).join("")}
        `).join("");

        list.querySelectorAll("[data-session]").forEach((button) => {
            button.addEventListener("click", () => this.openSession(button.dataset.session));
        });
        list.querySelectorAll("[data-ren]").forEach((button) => {
            button.addEventListener("click", () => this.renameSession(button.dataset.ren));
        });
        list.querySelectorAll("[data-del-session]").forEach((button) => {
            button.addEventListener("click", () => this.deleteSession(button.dataset.delSession));
        });
    }

    async newSession() {
        if (!this.currentKb) {
            this.showAlert("请先选择知识库", "error");
            return null;
        }
        try {
            const session = await this.api("/sessions", {
                method: "POST",
                body: { kb_id: this.currentKb.id },
            });
            this.currentSession = session;
            this.clearMessages();
            await this.loadSessions();
            this.syncUrl();
            this.setSidebarOpen(false);
            this.el["chat-input"].focus();
            return session;
        } catch (error) {
            this.showAlert(`新建对话失败：${error.message}`, "error");
            return null;
        }
    }

    async openSession(sessionId, { syncUrl = true } = {}) {
        this.currentSession = this.sessions.find((item) => item.id === sessionId) || null;
        if (!this.currentSession) return;
        this.renderSessions();
        this.clearMessages();
        if (syncUrl) this.syncUrl();
        this.setSidebarOpen(false);
        try {
            const data = await this.api(`/sessions/${sessionId}/messages`);
            let queryForAnswer = "";
            (data.messages || []).forEach((message) => {
                if (message.role === "user") queryForAnswer = message.content;
                const node = this.appendMessage(message.role, message.content, message.created_at);
                if (message.role === "user") this.addUserActions(node, message.content);
                if (message.role === "assistant") {
                    const sources = message.sources || [];
                    this.addMessageActions(node, queryForAnswer, sources);
                    this.attachEvidence(
                        node,
                        message.verification || null,
                        message.timings || {},
                        sources,
                        queryForAnswer,
                    );
                    if (sources.length) this.showSources(sources);
                }
            });
            this.scrollBottom();
        } catch (error) {
            this.showAlert(`加载历史失败：${error.message}`, "error");
        }
    }

    syncExportButton() {
        const button = this.el["export-btn"];
        if (button) button.disabled = !this.currentSession?.id;
    }

    exportSession() {
        if (!this.currentSession?.id) return;
        const link = document.createElement("a");
        link.href = `/api/v1/sessions/${encodeURIComponent(this.currentSession.id)}/export.md`;
        link.rel = "noopener";
        document.body.appendChild(link);
        link.click();
        link.remove();
    }

    async renameSession(sessionId) {
        const session = this.sessions.find((item) => item.id === sessionId);
        const title = prompt("对话名称", session?.title || "");
        if (!title?.trim()) return;
        try {
            await this.api(`/sessions/${sessionId}`, { method: "PATCH", body: { title: title.trim() } });
            await this.loadSessions();
        } catch (error) {
            this.showAlert(`重命名失败：${error.message}`, "error");
        }
    }

    async deleteSession(sessionId) {
        if (!confirm("删除这段对话？")) return;
        try {
            await this.api(`/sessions/${sessionId}`, { method: "DELETE" });
            if (this.currentSession?.id === sessionId) {
                this.currentSession = null;
                this.clearMessages();
            }
            await this.loadSessions();
            this.syncUrl();
        } catch (error) {
            this.showAlert(`删除失败：${error.message}`, "error");
        }
    }

    connectWebSocket() {
        if (this.ws && [WebSocket.OPEN, WebSocket.CONNECTING].includes(this.ws.readyState)) return;
        clearTimeout(this.reconnectTimer);
        const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
        try {
            this.ws = new WebSocket(`${protocol}//${window.location.host}/ws/chat`);
        } catch {
            this.updateStatus("连接失败", false);
            this.scheduleReconnect();
            return;
        }
        this.ws.onopen = () => {
            this.connected = true;
            this.updateStatus("已连接", true);
        };
        this.ws.onmessage = (event) => {
            try {
                this.handleEvent(JSON.parse(event.data)).catch((error) => console.error(error));
            } catch (error) {
                console.error(error);
            }
        };
        this.ws.onclose = () => {
            this.connected = false;
            this.updateStatus("连接中断", false);
            if (this.isStreaming) {
                this.isStreaming = false;
                this.activeRequestId = null;
                this.hideTypingIndicator();
                this.finalizeAssistant();
                this.setInputBusy(false);
            }
            this.scheduleReconnect();
        };
        this.ws.onerror = () => this.updateStatus("连接错误", false);
    }

    async ensureAgentWebSocket() {
        if (this.agentWs?.readyState === WebSocket.OPEN) return this.agentWs;
        const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
        const socket = new WebSocket(`${protocol}//${window.location.host}/api/v1/ws/agent`);
        this.agentWs = socket;
        socket.onmessage = (event) => {
            try {
                this.handleEvent(JSON.parse(event.data)).catch((error) => console.error(error));
            } catch (error) {
                console.error(error);
            }
        };
        socket.onclose = () => {
            if (this.agentMode && this.isStreaming) {
                this.isStreaming = false;
                this.activeRequestId = null;
                this.activeSocket = null;
                this.hideTypingIndicator();
                this.finalizeAssistant();
                this.setInputBusy(false);
                this.persistAgentTurn().catch(() => {});
            }
        };
        await new Promise((resolve, reject) => {
            const timer = setTimeout(() => reject(new Error("Agent 连接超时")), 5000);
            socket.onopen = () => {
                clearTimeout(timer);
                resolve();
            };
            socket.onerror = () => {
                clearTimeout(timer);
                reject(new Error("Agent 连接失败"));
            };
        });
        return socket;
    }

    scheduleReconnect() {
        clearTimeout(this.reconnectTimer);
        if (this.authGateActive) return;
        this.reconnectTimer = setTimeout(() => this.connectWebSocket(), 3000);
    }

    updateStatus(text, connected) {
        if (!this.el.status) return;
        this.el.status.textContent = text;
        this.el.status.className = `status ${connected ? "connected" : "disconnected"}`;
    }

    async sendMessage(queryOverride = null) {
        if (this.isStreaming) return;
        const input = this.el["chat-input"];
        const query = String(queryOverride ?? input.value).trim();
        if (!query) return;
        if (this.companyMode) {
            await this.sendCompanyTask(query);
            return;
        }
        if (this.teamMode) {
            await this.sendTeamMessage(query);
            return;
        }
        if (!this.currentKb) {
            this.showAlert("请先选择知识库", "error");
            return;
        }
        if (this.agentMode && !this.activeAgent) {
            this.openAgents();
            return;
        }
        if (!this.agentMode && !this.connected) {
            this.showAlert("连接尚未就绪", "error");
            return;
        }
        if (!this.currentSession && !(await this.newSession())) return;

        let socket = this.ws;
        if (this.agentMode) {
            try {
                socket = await this.ensureAgentWebSocket();
            } catch (error) {
                this.showAlert(error.message, "error");
                return;
            }
        }

        const userMessage = this.appendMessage("user", query);
        this.addUserActions(userMessage, query);
        input.value = "";
        this.resizeComposer();
        this.isStreaming = true;
        this.activeRequestId = window.crypto?.randomUUID?.()
            || `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
        this.activeSocket = socket;
        this.lastUserQuery = query;
        this.currentSources = [];
        this.currentVerification = null;
        this.currentTimings = {};
        this.completedRequestId = null;
        this.lastAssistantMessage = null;
        this.pendingAgentPersist = this.agentMode ? { query } : null;
        this.setInputBusy(true);
        this.showTypingIndicator();
        socket.send(JSON.stringify({
            query,
            top_k: this.topK,
            session_id: this.currentSession.id,
            kb_id: this.currentKb.id,
            direct: this.directMode,
            agent_id: this.agentMode ? this.activeAgent.id : null,
            request_id: this.activeRequestId,
        }));
    }

    async sendTeamMessage(query) {
        const input = this.el["chat-input"];
        if (!this.currentSession && this.currentKb) await this.newSession();

        this.appendMessage("user", query);
        input.value = "";
        this.resizeComposer();
        this.isStreaming = true;
        this.activeRequestId = window.crypto?.randomUUID?.()
            || `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
        this.lastUserQuery = query;
        this.currentSources = [];
        this.currentVerification = null;
        this.currentTimings = {};
        this.teamAbortController = new AbortController();
        this.setInputBusy(true);
        this.showTypingIndicator();

        try {
            const result = await this.api("/agent/team/chat", {
                method: "POST",
                signal: this.teamAbortController.signal,
                body: {
                    query,
                    session_id: this.currentSession?.id || null,
                    decision_type: "business_event",
                    action_mode: "assisted",
                    source_channel: "agent_chat",
                },
            });
            this.hideTypingIndicator();
            const sources = (result.evidence || []).map((item, index) => ({
                ...item,
                index: item.index || index + 1,
                title: item.title || [item.agent_name, item.source].filter(Boolean).join(" · "),
            }));
            this.currentSources = sources;
            this.currentVerification = sources.length
                ? { status: "partial" }
                : null;
            const message = this.appendMessage("assistant", result.answer || "团队未返回可展示的回答。");
            this.renderTeamResult(message, result);
            this.addMessageActions(message, query, sources);
            this.attachEvidence(message, this.currentVerification, {}, sources, query);
            if (sources.length) this.showSources(sources);
            await this.persistTeamTurn(query, result, sources);
        } catch (error) {
            if (error.name !== "AbortError") {
                this.hideTypingIndicator();
                this.appendMessage("assistant", `团队处理失败：${error.message}`);
                this.showAlert(`团队处理失败：${error.message}`, "error");
            }
        } finally {
            this.teamAbortController = null;
            this.activeRequestId = null;
            this.isStreaming = false;
            this.setInputBusy(false);
            this.loadSessions();
        }
    }

    async sendCompanyTask(query) {
        if (this.orgSubmitting) return;
        const taskText = String(query || "").trim();
        if (!taskText) return;
        if (!this.companyMode) this.setConversationMode("company", { loadOrganization: false });
        this.orgSubmitting = true;
        const input = this.el["chat-input"];
        const sendButton = this.el["send-btn"];
        input.disabled = true;
        if (sendButton) sendButton.disabled = true;
        try {
            const run = await this.api("/company-workflow/runs", {
                method: "POST",
                body: {
                    title: taskText.slice(0, 80),
                    question: taskText,
                    event_summary: "",
                    risk_level: this.orgRiskLevel || "medium",
                    requires_approval: Boolean(this.orgRequiresApproval),
                    auto_start: true,
                },
            });
            input.value = "";
            this.resizeComposer();
            this.modeInitialized = true;
            this.orgTab = "runs";
            this.orgSelectedRunId = run.id;
            this.orgRun = run;
            this.orgCase = null;
            this.orgRunError = "";
            this.stopOrganizationPolling();
            await this.loadOrganizationOverview({ render: false });
            this.renderOrganizationWorkspace();
            this.replaceOrganizationRunPanels();
            const nodeCount = Array.isArray(run.tasks) ? run.tasks.length : 0;
            this.showAlert(`公司任务已生成 ${nodeCount} 个四层协同节点`, "success");
            this.startOrganizationRunPolling(run.id);
        } catch (error) {
            this.showAlert(`公司任务启动失败：${error.message}`, "error");
        } finally {
            this.orgSubmitting = false;
            input.disabled = false;
            if (sendButton) sendButton.disabled = false;
            if (this.companyMode) input.focus();
        }
    }

    updateOrganizationTopbar() {
        if (!this.companyMode) return;
        const summary = this.orgOverview?.summary || null;
        this.el["current-kb-name"].textContent = "我的智能组织";
        this.el["kb-meta"].textContent = summary
            ? `${summary.active_employees} 位数字员工在岗 · ${summary.ready_departments}/${summary.department_count} 个部门就绪`
            : "数字员工与任务办理";
    }

    organizationStatusLabel(status) {
        const labels = {
            active: "在岗",
            paused: "已暂停",
            retired: "已停用",
            missing: "待部署",
            pending: "等待",
            ready: "可执行",
            running: "执行中",
            succeeded: "已完成",
            failed: "失败",
            blocked: "阻断",
            cancelled: "已取消",
            queued: "排队中",
            completed: "已完成",
            pending_review: "待审批",
            changes_requested: "待补充",
            approved: "已批准",
            rejected: "已拒绝",
            executing: "执行中",
            awaiting_approval: "待审批",
            unknown: "未知",
        };
        return labels[String(status || "").toLowerCase()] || String(status || "未知");
    }

    organizationEmployeeName(employee) {
        const raw = String(employee?.name || employee?.role_name || "数字员工").trim();
        return raw.replace(/数字员工$/, "") || raw || "数字员工";
    }

    organizationDepartmentName(code) {
        const value = String(code || "");
        if (!value) return "公司";
        const department = (this.orgOverview?.departments || [])
            .find((item) => item.code === value || item.name === value);
        return department?.name || value;
    }

    organizationRoleName(roleCode) {
        const value = String(roleCode || "");
        if (!value) return "数字员工";
        const role = (this.orgOverview?.roles || [])
            .find((item) => item.role_code === value);
        return role?.name || value;
    }

    organizationRunStageLabel(stage) {
        const labels = {
            queued: "等待受理",
            pending: "等待开始",
            decision: "决策层定责",
            decision_tasks: "决策层定责",
            intake: "客户任务受理",
            running_tasks: "各部门办理中",
            executing: "岗位执行中",
            awaiting_review: "等待人工审批",
            case_pending_review: "等待人工审批",
            pending_review: "等待人工审批",
            changes_requested: "待补充材料",
            approved: "审批已通过",
            rejected: "审批未通过",
            completed: "办理完成",
            succeeded: "办理完成",
            failed: "需要处理",
            cancelled: "已取消",
        };
        return labels[String(stage || "").toLowerCase()] || "任务办理中";
    }

    organizationRunDisplayStatus(run) {
        const linkedCaseStatus = this.orgCase && run?.case_id && this.orgCase.id === run.case_id
            ? String(this.orgCase.status || "")
            : "";
        const caseStatus = linkedCaseStatus || String(run?.case_status || "");
        if (caseStatus === "changes_requested") return "changes_requested";
        if (run?.needs_review || caseStatus === "pending_review") {
            return "pending_review";
        }
        if (caseStatus === "rejected") return "rejected";
        if (caseStatus === "approved") return "approved";
        return String(run?.status || "pending");
    }

    organizationRunTone(run) {
        const status = this.organizationRunDisplayStatus(run);
        if (["pending_review", "changes_requested"].includes(status)) return "warn";
        return this.organizationTone(status, "run");
    }

    organizationRiskLabel(risk) {
        const labels = { low: "常规任务", medium: "需要关注", high: "高风险", critical: "重大风险" };
        return labels[String(risk || "medium").toLowerCase()] || String(risk || "未知风险");
    }

    organizationTone(status, kind = "run") {
        const value = String(status || "").toLowerCase();
        if (kind === "role") {
            if (value === "active") return "ok";
            if (value === "paused") return "warn";
            return "bad";
        }
        if (kind === "case") {
            if (["approved", "completed", "succeeded"].includes(value)) return "ok";
            if (["pending_review", "changes_requested", "awaiting_approval"].includes(value)) return "warn";
            if (["rejected", "failed", "cancelled"].includes(value)) return "bad";
            return "info";
        }
        if (["succeeded", "completed", "approved"].includes(value)) return "ok";
        if (["paused", "blocked", "awaiting_approval"].includes(value)) return "warn";
        if (["failed", "cancelled", "missing", "rejected"].includes(value)) return "bad";
        return "info";
    }

    organizationStageLabel(stage) {
        const labels = {
            D1: "客户任务受理",
            D2: "意图与风险分析",
            D3: "责任与工作方式决策",
            E1: "高层部门分析",
            E2: "项目核心方案设计",
            P1: "任务拆解与派发",
            W1: "基层岗位执行",
            M1: "中层逐项验收",
            W2: "基层返工",
            E3: "高层最终汇报",
            H1: "人工审批",
            A1: "受控执行",
            L1: "复盘与规则回流",
        };
        return labels[String(stage || "")] || String(stage || "任务节点");
    }

    organizationLevelLabel(level) {
        const labels = {
            decision: "决策层",
            executive: "高层领导",
            middle: "中层领导",
            worker: "基层岗位",
        };
        return labels[String(level || "")] || String(level || "协作节点");
    }

    organizationFormatTime(value) {
        if (!value) return "—";
        let parsed = value;
        if (typeof value === "string") {
            const text = value.trim();
            // 服务端统一保存不带时区的 UTC 时间；直接交给 Date 会被浏览器误当成本地时间。
            const naiveUtc = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?$/;
            parsed = naiveUtc.test(text) ? `${text.replace(" ", "T")}Z` : text;
        }
        const date = new Date(parsed);
        if (Number.isNaN(date.getTime())) return String(value);
        const pad = (number) => String(number).padStart(2, "0");
        const now = new Date();
        const sameDay = date.getFullYear() === now.getFullYear()
            && date.getMonth() === now.getMonth()
            && date.getDate() === now.getDate();
        const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
        const isYesterday = date.getFullYear() === yesterday.getFullYear()
            && date.getMonth() === yesterday.getMonth()
            && date.getDate() === yesterday.getDate();
        const clock = pad(date.getHours()) + ":" + pad(date.getMinutes());
        if (sameDay) return "今天 " + clock;
        if (isYesterday) return "昨天 " + clock;
        const day = date.getFullYear() === now.getFullYear()
            ? (date.getMonth() + 1) + "月" + date.getDate() + "日 " + clock
            : date.getFullYear() + "年" + (date.getMonth() + 1) + "月" + date.getDate() + "日 " + clock;
        return day;
    }

    organizationListMarkup(items, emptyText = "未配置") {
        const values = Array.isArray(items) ? items : (items ? [items] : []);
        if (!values.length) return '<p class="org-muted">' + this.esc(emptyText) + '</p>';
        return '<ul class="org-bullet-list">' + values.map((item) => {
            const text = typeof item === "string" ? item : JSON.stringify(item);
            return '<li>' + this.esc(text) + '</li>';
        }).join("") + '</ul>';
    }

    stopOrganizationPolling() {
        if (this.orgPollTimer) clearTimeout(this.orgPollTimer);
        this.orgPollTimer = null;
        this.orgPollRunId = null;
    }

    async loadOrganizationOverview({ render = true } = {}) {
        if (this.orgLoading && this.orgLoadPromise) return this.orgLoadPromise;
        this.orgLoading = true;
        this.orgError = "";
        if (render && this.companyMode) this.renderOrganizationWorkspace();
        this.orgLoadPromise = (async () => {
            try {
                const data = await this.api("/organization");
                this.orgOverview = data;
                this.updateOrganizationTopbar();
                return data;
            } catch (error) {
                this.orgError = error.message || "组织总览加载失败";
                return null;
            } finally {
                this.orgLoading = false;
                this.orgLoadPromise = null;
                if (render && this.companyMode) this.renderOrganizationWorkspace();
            }
        })();
        return this.orgLoadPromise;
    }

    async ensureOrganizationWorkspace() {
        if (!this.companyMode) return;
        if (!this.orgOverview) {
            await this.loadOrganizationOverview({ render: true });
        }
        if (!this.companyMode) return;
        const runs = this.orgOverview?.recent_runs || [];
        if (this.orgTab === "runs" && !this.orgSelectedRunId && runs.length && window.innerWidth > 900) {
            await this.selectOrganizationRun(runs[0].id);
            return;
        }
        this.renderOrganizationWorkspace();
        if (this.orgTab === "runs" && this.orgSelectedRunId && this.orgRun
            && ["pending", "running"].includes(this.orgRun.status)) {
            this.startOrganizationRunPolling(this.orgSelectedRunId);
        }
    }

    async refreshOrganizationWorkspace() {
        if (this.orgLoading) return;
        const data = await this.loadOrganizationOverview({ render: true });
        if (!data) {
            this.showAlert(`刷新失败：${this.orgError || "未知错误"}`, "error");
            return;
        }
        if (this.orgTab === "runs" && this.orgSelectedRunId) {
            await this.fetchOrganizationRun(this.orgSelectedRunId, { refreshOverviewOnTerminal: false });
        }
        this.showAlert("组织总览已刷新", "success");
    }

    handleOrganizationWorkspaceClick(event) {
        if (!(event.target instanceof Element)) return;
        const button = event.target.closest("button");
        if (!button) return;
        if (button.dataset.orgTab) {
            this.switchOrganizationTab(button.dataset.orgTab);
            return;
        }
        if (button.hasAttribute("data-org-refresh")) {
            this.refreshOrganizationWorkspace();
            return;
        }
        if (button.hasAttribute("data-org-focus-input")) {
            this.focusOrganizationComposer();
            return;
        }
        if (button.hasAttribute("data-org-back-runs")) {
            this.orgDetailPaneOpen = false;
            this.renderOrganizationWorkspace();
            return;
        }
        if (button.hasAttribute("data-org-clear-employee-filters")) {
            this.orgEmployeeQuery = "";
            this.orgDepartmentFilter = "all";
            this.orgEmployeeStatus = "all";
            this.renderOrganizationWorkspace();
            return;
        }
        if (button.hasAttribute("data-org-clear-run-filters")) {
            this.orgRunQuery = "";
            this.orgRunFilter = "all";
            this.renderOrganizationWorkspace();
            return;
        }
        if (button.hasAttribute("data-org-open-agents")) {
            this.openAgents();
            return;
        }
        if (button.hasAttribute("data-org-open-decisions")) {
            this.openDecisions();
            return;
        }
        if (button.dataset.orgRole) {
            this.openOrganizationRole(button.dataset.orgRole);
            return;
        }
        if (button.dataset.orgEmployee) {
            this.openOrganizationEmployee(button.dataset.orgEmployee);
            return;
        }
        if (button.dataset.orgEmployeeChat) {
            this.chatWithOrganizationEmployee(button.dataset.orgEmployeeChat);
            return;
        }
        if (button.dataset.orgApprovalRun) {
            this.selectOrganizationRun(button.dataset.orgApprovalRun, { focusCase: true });
            return;
        }
        if (button.dataset.orgApprovalCase) {
            this.selectOrganizationApprovalCase(button.dataset.orgApprovalCase);
            return;
        }
        if (button.hasAttribute("data-org-approval-close")) {
            this.orgApprovalCaseId = null;
            this.orgApprovalCase = null;
            this.orgApprovalCaseError = "";
            this.orgReviewNote = "";
            this.renderOrganizationWorkspace();
            return;
        }
        if (button.dataset.orgReviewPreset) {
            this.fillOrganizationReviewNote(button.dataset.orgReviewPreset, button.dataset.orgReviewText || "");
            return;
        }
        if (button.dataset.orgRun) {
            this.selectOrganizationRun(button.dataset.orgRun);
            return;
        }
        if (button.dataset.orgAction && button.dataset.orgRunId) {
            this.controlOrganizationRun(button.dataset.orgRunId, button.dataset.orgAction);
            return;
        }
        if (button.dataset.orgSuggestion) {
            const input = this.el["chat-input"];
            input.value = button.dataset.orgSuggestion;
            this.resizeComposer();
            input.focus();
            this.showAlert("示例任务已填入输入框，可直接发送或继续修改", "success");
            return;
        }
        if (button.dataset.orgCaseAction && button.dataset.orgCaseId) {
            this.reviewOrganizationCase(button.dataset.orgCaseId, button.dataset.orgCaseAction);
        }
    }

    switchOrganizationTab(tab) {
        const allowed = new Set(["employees", "structure", "runs", "approvals"]);
        this.orgTab = allowed.has(tab) ? tab : "employees";
        if (this.orgTab !== "runs") this.stopOrganizationPolling();
        const runs = this.orgOverview?.recent_runs || [];
        if (this.orgTab === "runs" && !this.orgSelectedRunId && runs.length && window.innerWidth > 900) {
            this.selectOrganizationRun(runs[0].id);
            return;
        }
        this.renderOrganizationWorkspace();
        if (this.orgTab === "runs" && this.orgSelectedRunId) {
            if (!this.orgRun) this.fetchOrganizationRun(this.orgSelectedRunId);
            else if (["pending", "running"].includes(this.orgRun.status)) {
                this.startOrganizationRunPolling(this.orgSelectedRunId);
            }
        }
    }

    renderOrganizationWorkspace() {
        const box = this.el["organization-workspace"];
        if (!box) return;
        const data = this.orgOverview;
        if (!data) {
            const title = this.orgLoading ? "正在加载我的智能组织" : "我的智能组织暂时无法加载";
            const detail = this.orgLoading
                ? "正在汇总公司模型、岗位员工、部门知识库和公司任务。"
                : (this.orgError || "请刷新后重试。");
            box.innerHTML = [
                '<div class="org-shell">',
                '<section class="org-empty-state">',
                '<strong>' + this.esc(title) + '</strong>',
                '<p>' + this.esc(detail) + '</p>',
                '<button class="btn btn-secondary btn-sm" type="button" data-org-refresh>重新加载</button>',
                '</section>',
                '</div>',
            ].join("");
            return;
        }
        const summary = data.summary || {};
        const approvalCount = Number(summary.pending_approvals || 0);
        const content = this.orgTab === "runs"
            ? this.renderOrganizationRunsTab()
            : this.orgTab === "employees"
                ? this.renderOrganizationEmployeesTab()
                : this.orgTab === "approvals"
                    ? this.renderOrganizationApprovalsTab()
                    : this.renderOrganizationStructureTab();
        box.innerHTML = [
            '<div class="org-shell">',
            this.renderOrganizationHero(),
            this.renderOrganizationMetrics(),
            this.renderOrganizationNotices(),
            '<section class="org-toolbar">',
            '<div class="org-tabs" role="tablist" aria-label="我的智能组织视图">',
            '<button type="button" role="tab" aria-selected="' + String(this.orgTab === "employees") + '" data-org-tab="employees">我的员工 <span class="org-tabs-count">' + Number(summary.active_employees || 0) + '</span></button>',
            '<button type="button" role="tab" aria-selected="' + String(this.orgTab === "structure") + '" data-org-tab="structure">组织架构 <span class="org-tabs-count">' + Number(summary.department_count || 0) + '</span></button>',
            '<button type="button" role="tab" aria-selected="' + String(this.orgTab === "runs") + '" data-org-tab="runs">任务办理 <span class="org-tabs-count">' + Number(summary.company_runs?.total || 0) + '</span></button>',
            '<button type="button" role="tab" aria-selected="' + String(this.orgTab === "approvals") + '" data-org-tab="approvals">待我审批 <span class="org-tabs-count' + (approvalCount ? ' is-warn' : '') + '">' + approvalCount + '</span></button>',
            '</div>',
            '<span class="org-toolbar-meta">办理流程：明确责任 → 逐层验收 → 你确认后执行</span>',
            '</section>',
            '<div id="org-tab-content">' + content + '</div>',
            '</div>',
        ].join("");
    }

    renderOrganizationHero() {
        const company = this.orgOverview?.company || {};
        const summary = this.orgOverview?.summary || {};
        const riskLevels = [
            ["low", "常规任务"],
            ["medium", "需要重点关注"],
            ["high", "高风险"],
            ["critical", "重大风险"],
        ];
        const riskOptions = riskLevels.map((item) => (
            '<option value="' + item[0] + '"' + (this.orgRiskLevel === item[0] ? ' selected' : '') + '>' + item[1] + '</option>'
        )).join("");
        return [
            '<section class="org-hero">',
            '<div class="org-hero-copy">',
            '<p class="org-eyebrow">' + this.esc(company.name || "AI 数字员工工作台") + '</p>',
            '<h2>我的智能组织</h2>',
            '<p class="org-hero-lead">' + this.esc(Number(summary.active_employees || 0) + ' 位数字员工在岗，覆盖 ' + Number(summary.department_count || 0) + ' 个部门。把目标交给组织，系统会安排责任部门、拆解任务、逐层验收，并在关键动作前请你确认。') + '</p>',
            '<div class="org-hero-rules">',
            '<div class="org-rule"><span>每个任务都有明确的责任人、交付标准和办理记录。</span></div>',
            company.human_governance_rule ? '<div class="org-rule"><span>' + this.esc(company.human_governance_rule) + '</span></div>' : '',
            '<div class="org-rule"><span>资料不足时先补齐依据，不猜测，也不编造已完成状态。</span></div>',
            '</div>',
            '<div class="org-hero-actions">',
            '<button class="btn btn-primary btn-sm" type="button" data-org-focus-input>交代一项任务</button>',
            '<button class="btn btn-secondary btn-sm" type="button" data-org-open-agents>管理数字员工</button>',
            '<button class="btn btn-ghost btn-sm org-hero-refresh" type="button" data-org-refresh' + (this.orgLoading ? ' disabled' : '') + '>' + (this.orgLoading ? '刷新中…' : '刷新') + '</button>',
            '</div>',
            '</div>',
            '<aside class="org-policy-card">',
            '<h3>新任务默认规则</h3>',
            '<label>风险等级<select data-org-risk>' + riskOptions + '</select></label>',
            '<label class="org-policy-check"><input type="checkbox" data-org-requires-approval' + (this.orgRequiresApproval ? ' checked' : '') + '><span>关键动作执行前必须由我确认</span></label>',
            '<p>在下方写下目标、期限、预算或验收要求，系统会自动安排对应岗位办理。</p>',
            '</aside>',
            '</section>',
        ].join("");
    }

    renderOrganizationMetrics() {
        const summary = this.orgOverview?.summary || {};
        const runs = summary.company_runs || {};
        const actionableApprovals = Number(summary.pending_approvals || 0);
        const pendingApprovalItems = Number(summary.pending_approval_items || actionableApprovals);
        const approvalHint = actionableApprovals > 0
            ? (pendingApprovalItems > actionableApprovals
                ? '另有 ' + (pendingApprovalItems - actionableApprovals) + ' 项正在等待他人审批'
                : '点击“待我审批”立即处理')
            : pendingApprovalItems > 0
                ? pendingApprovalItems + ' 项正在等待他人审批'
                : '当前没有待审批事项';
        const cards = [
            {
                label: "在岗数字员工",
                value: Number(summary.active_employees || 0) + "/" + Number(summary.total_roles || 0),
                hint: Number(summary.paused_employees || 0) + " 人暂停 · " + Number(summary.missing_roles || 0) + " 个岗位待补",
            },
            {
                label: "部门知识库",
                value: Number(summary.knowledge_bases || 0) + "/" + Number(summary.department_count || 0),
                hint: "资料、制度与业务口径分开管理",
            },
            {
                label: "正在办理",
                value: String(Number(runs.active || 0)),
                hint: Number(runs.paused || 0) + " 项暂停 · " + Number(summary.ready_departments || 0) + " 个部门可接任务",
            },
            {
                label: "待我审批",
                value: String(actionableApprovals),
                hint: approvalHint,
                attention: actionableApprovals > 0,
            },
            {
                label: "累计任务",
                value: String(Number(runs.total || 0)),
                hint: "已确认 " + Number(runs.workflow_completed || 0) + " · 待确认 " + Number(runs.awaiting_review || 0) + " · 已取消 " + Number(runs.cancelled || 0),
            },
        ];
        return '<section class="org-metrics">' + cards.map((card) => (
            '<article class="org-metric-card' + (card.attention ? ' is-attention' : '') + '">' +
            '<span>' + this.esc(card.label) + '</span>' +
            '<strong>' + this.esc(card.value) + '</strong>' +
            '<small>' + this.esc(card.hint) + '</small>' +
            '</article>'
        )).join("") + '</section>';
    }

    renderOrganizationNotices() {
        const data = this.orgOverview || {};
        const summary = data.summary || {};
        const model = data.model || {};
        const notices = [];
        if (model.valid === false) {
            const errors = Array.isArray(model.errors) && model.errors.length
                ? model.errors.join("；")
                : "请运行组织模型校验。";
            notices.push('<div class="org-notice is-bad"><span>组织模型校验未通过：' + this.esc(errors) + '</span></div>');
        }
        if (Number(summary.missing_roles || 0) > 0) {
            const missing = (summary.missing_role_codes || []).join("、");
            notices.push('<div class="org-notice"><span>仍有 ' + Number(summary.missing_roles) + ' 个岗位待部署' + (missing ? '：' + this.esc(missing) : '') + '。缺岗部门不会被标记为可运行。</span></div>');
        }
        if (Number(summary.duplicate_roles || 0) > 0) {
            notices.push('<div class="org-notice"><span>有 ' + Number(summary.duplicate_roles) + ' 个岗位绑定多个员工，请确认唯一责任边界。</span></div>');
        }
        if (Number(summary.unmodeled_employees || 0) > 0) {
            notices.push('<div class="org-notice"><span>发现 ' + Number(summary.unmodeled_employees) + ' 个未归档员工，不计入当前公司岗位，可在组织架构底部查看。</span></div>');
        }
        if (!notices.length && model.valid) {
            notices.push('<div class="org-notice is-ok"><span>组织运行正常：' + Number(summary.active_employees || 0) + ' 位数字员工在岗，' + Number(summary.ready_departments || 0) + ' 个部门资料与责任链已就绪。</span></div>');
        }
        return notices.join("");
    }

    renderOrganizationEmployeesTab() {
        const employees = Array.isArray(this.orgOverview?.employees) ? this.orgOverview.employees : [];
        const departments = Array.isArray(this.orgOverview?.departments) ? this.orgOverview.departments : [];
        const departmentOptions = [
            '<option value="all"' + (this.orgDepartmentFilter === "all" ? ' selected' : '') + '>全部部门</option>',
            ...departments.map((item) => (
                '<option value="' + this.esc(item.code) + '"' + (this.orgDepartmentFilter === item.code ? ' selected' : '') + '>' + this.esc(item.name || item.code) + '</option>'
            )),
        ].join("");
        const statusOptions = [
            ["all", "全部状态"],
            ["active", "在岗"],
            ["paused", "暂停接单"],
            ["retired", "已停用"],
        ].map((item) => (
            '<option value="' + item[0] + '"' + (this.orgEmployeeStatus === item[0] ? ' selected' : '') + '>' + item[1] + '</option>'
        )).join("");
        return [
            '<section class="org-employee-panel">',
            '<div class="org-section-head"><div><h3>我的数字员工</h3><p>查看每位员工负责什么、最近做了什么，也可以直接找对应岗位沟通。</p></div><span>' + employees.length + ' 人</span></div>',
            '<div class="org-employee-toolbar">',
            '<label class="org-search-field"><span>搜索</span><input type="search" data-org-employee-search value="' + this.esc(this.orgEmployeeQuery) + '" placeholder="姓名、岗位、部门或职责"></label>',
            '<label><span>部门</span><select data-org-employee-department>' + departmentOptions + '</select></label>',
            '<label><span>状态</span><select data-org-employee-status>' + statusOptions + '</select></label>',
            '</div>',
            '<div id="org-employee-results">' + this.renderOrganizationEmployeeResults() + '</div>',
            '</section>',
        ].join("");
    }

    filteredOrganizationEmployees() {
        const employees = Array.isArray(this.orgOverview?.employees) ? this.orgOverview.employees : [];
        const query = String(this.orgEmployeeQuery || "").trim().toLowerCase();
        return employees.filter((employee) => {
            if (this.orgDepartmentFilter !== "all" && employee.department_code !== this.orgDepartmentFilter) {
                return false;
            }
            if (this.orgEmployeeStatus !== "all" && String(employee.status || "") !== this.orgEmployeeStatus) {
                return false;
            }
            if (!query) return true;
            const text = [
                employee.name,
                employee.role_name,
                employee.department_name,
                employee.level_name,
                employee.purpose,
                employee.kb_name,
                ...(employee.tasks || []),
            ].join(" ").toLowerCase();
            return text.includes(query);
        });
    }

    renderOrganizationEmployeeResults() {
        const all = Array.isArray(this.orgOverview?.employees) ? this.orgOverview.employees : [];
        const employees = this.filteredOrganizationEmployees();
        if (!all.length) {
            return '<div class="org-empty-state"><strong>还没有数字员工</strong><p>可先创建员工并绑定部门知识库，再回到这里安排任务。</p><button class="btn btn-primary btn-sm" type="button" data-org-open-agents>创建数字员工</button></div>';
        }
        if (!employees.length) {
            return '<div class="org-empty-state"><strong>没有找到符合条件的员工</strong><p>可以换一个关键词，或清除部门与状态筛选。</p><button class="btn btn-secondary btn-sm" type="button" data-org-clear-employee-filters>清除筛选</button></div>';
        }
        return [
            '<div class="org-employee-result-meta"><span>显示 ' + employees.length + ' / ' + all.length + ' 位数字员工</span><span>所有结论均受岗位职责、知识库范围和审批边界约束</span></div>',
            '<div class="org-employee-grid">' + employees.map((employee) => this.renderOrganizationEmployeeCard(employee)).join("") + '</div>',
        ].join("");
    }

    updateOrganizationEmployeeResults() {
        const box = document.getElementById("org-employee-results");
        if (box) box.innerHTML = this.renderOrganizationEmployeeResults();
    }

    renderOrganizationEmployeeCard(employee) {
        const status = String(employee.status || "active");
        const active = status === "active";
        const activity = employee.activity || {};
        const label = this.organizationEmployeeName(employee);
        const initial = Array.from(label)[0] || "员";
        const docs = Number(employee.kb_doc_count || 0);
        const runs = Number(activity.runs_30d || 0);
        const succeeded = Number(activity.succeeded_30d || 0);
        const activeTasks = Number(activity.active_company_tasks || 0);
        const recent = Array.isArray(activity.recent_activity) ? activity.recent_activity : [];
        const latest = recent[0];
        const activityText = runs
            ? ('近 30 天办理 ' + runs + ' 次 · 成功 ' + succeeded + ' 次')
            : "近 30 天暂无单独办理记录";
        const taskText = activeTasks > 0 ? ('手头有 ' + activeTasks + ' 项待办') : "当前没有在办任务";
        return [
            '<article class="org-employee-card dept-' + this.esc(employee.department_code || "company") + (active ? '' : ' is-inactive') + '" data-employee-card="' + this.esc(employee.id) + '">',
            '<div class="org-employee-head">',
            '<span class="org-avatar" aria-hidden="true">' + this.esc(initial) + '</span>',
            '<div class="org-employee-title">',
            '<div><h4>' + this.esc(label) + '</h4><span class="status-pill ' + this.organizationTone(status, "role") + '">' + this.esc(this.organizationStatusLabel(status)) + '</span></div>',
            '<p>' + this.esc((employee.department_name || this.organizationDepartmentName(employee.department_code)) + " · " + (employee.level_name || this.organizationLevelLabel(employee.level)) + " · 汇报给 " + (employee.reports_to_name || "经营管理委员会")) + '</p>',
            '</div>',
            '</div>',
            '<p class="org-employee-purpose">' + this.esc(employee.purpose || "按岗位职责和知识库范围完成工作。") + '</p>',
            '<div class="org-employee-stats">',
            '<div><strong>' + runs + '</strong><span>近 30 天办理</span></div>',
            '<div><strong>' + activeTasks + '</strong><span>在办事项</span></div>',
            '<div><strong>' + docs + '</strong><span>份部门资料</span></div>',
            '</div>',
            '<div class="org-employee-activity"><span>' + this.esc(activityText) + '</span><span>' + this.esc(taskText) + '</span></div>',
            '<div class="org-employee-latest">' + (latest
                ? '<span>最近履职</span><strong>' + this.esc(latest.summary || "已记录办理结果") + '</strong><small>' + this.esc(this.organizationFormatTime(latest.at)) + '</small>'
                : '<span>最近履职</span><strong>暂无个人办理记录</strong>') + '</div>',
            '<div class="org-employee-foot">',
            '<span class="org-employee-kb">' + this.esc(employee.kb_name || "未绑定知识库") + '</span>',
            '<div class="org-employee-actions">',
            '<button class="btn btn-ghost btn-sm" type="button" data-org-employee="' + this.esc(employee.id) + '">查看档案</button>',
            '<button class="btn btn-primary btn-sm" type="button" data-org-employee-chat="' + this.esc(employee.id) + '"' + (active ? '' : ' disabled') + '>' + (active ? '找 TA 聊聊' : '当前不可接单') + '</button>',
            '</div>',
            '</div>',
            '</article>',
        ].join("");
    }

    focusOrganizationComposer() {
        const input = this.el["chat-input"];
        if (!input) return;
        input.placeholder = "例如：请在周五前评估新的客服 FAQ 方案，重点检查准确率、资料缺口和需要我审批的风险";
        input.scrollIntoView({ behavior: "smooth", block: "center" });
        input.focus();
    }

    async chatWithOrganizationEmployee(employeeId) {
        const employee = (this.orgOverview?.employees || []).find((item) => item.id === employeeId);
        if (!employee) return;
        if (employee.status !== "active") {
            this.showAlert("这位数字员工当前不在岗，请先恢复接单", "error");
            return;
        }
        if (!this.agents.length) await this.loadAgents();
        let agent = this.agents.find((item) => item.id === employeeId);
        if (!agent) {
            try {
                agent = await this.api("/agents/" + encodeURIComponent(employeeId));
            } catch (error) {
                this.showAlert("读取员工信息失败：" + error.message, "error");
                return;
            }
        }
        if (!agent) return;
        await this.activateAgent(agent);
        this.closeAllModals();
        this.showAlert('已切换到“' + this.organizationEmployeeName(employee) + '”，可以直接交代事情', "success");
    }

    openOrganizationEmployee(employeeId) {
        const employee = (this.orgOverview?.employees || []).find((item) => item.id === employeeId);
        if (!employee) return;
        const status = String(employee.status || "active");
        const activity = employee.activity || {};
        const label = this.organizationEmployeeName(employee);
        const section = (title, value, fallback) => {
            const body = Array.isArray(value)
                ? this.organizationListMarkup(value, fallback)
                : '<p>' + this.esc(value || fallback) + '</p>';
            return '<section class="org-role-detail-section"><h4>' + this.esc(title) + '</h4>' + body + '</section>';
        };
        const fields = [
            ["所属部门", employee.department_name || this.organizationDepartmentName(employee.department_code)],
            ["岗位层级", employee.level_name || this.organizationLevelLabel(employee.level)],
            ["直属上级", employee.reports_to_name || "经营管理委员会"],
            ["绑定知识库", employee.kb_name || "未绑定"],
            ["近 30 天办理", Number(activity.runs_30d || 0) + " 次 · 成功 " + Number(activity.succeeded_30d || 0) + " 次"],
            ["当前在办", Number(activity.active_company_tasks || 0) + " 项 · 累计完成节点 " + Number(activity.completed_company_tasks || 0) + " 个"],
        ].map((item) => '<div class="org-role-detail-field"><span>' + this.esc(item[0]) + '</span><strong>' + this.esc(String(item[1])) + '</strong></div>').join("");
        const recent = Array.isArray(activity.recent_activity) ? activity.recent_activity : [];
        const recentMarkup = recent.length
            ? '<ul class="org-recent-list">' + recent.slice(0, 6).map((item) => [
                '<li>',
                '<div class="org-recent-head">',
                '<span class="status-pill ' + this.organizationTone(item.status, "run") + '">' + this.esc(this.organizationStatusLabel(item.status)) + '</span>',
                '<time>' + this.esc(this.organizationFormatTime(item.at)) + '</time>',
                '</div>',
                '<p>' + this.esc(item.summary || "已记录办理结果") + '</p>',
                '</li>',
            ].join("")).join("") + '</ul>'
            : '<p class="org-muted">近 30 天暂无个人办理记录；组织协作产生的履职统计会显示在上方。</p>';
        this.el["modal-title"].textContent = label + " · 数字员工档案";
        this.el["modal-body"].innerHTML = [
            '<div class="org-role-detail">',
            '<div class="org-role-detail-hero org-employee-profile-hero">',
            '<span class="org-avatar" aria-hidden="true">' + this.esc(Array.from(label)[0] || "员") + '</span>',
            '<div><span class="status-pill ' + this.organizationTone(status, "role") + '">' + this.esc(this.organizationStatusLabel(status)) + '</span>',
            '<h3>' + this.esc(label) + '</h3><p>' + this.esc(employee.purpose || "按岗位职责和知识库范围完成工作。") + '</p></div>',
            '</div>',
            '<div class="org-role-detail-grid">' + fields + '</div>',
            '<section class="org-role-detail-section"><h4>最近办理记录</h4>' + recentMarkup + '</section>',
            section("主要职责", employee.tasks || employee.responsibilities, "未配置职责"),
            section("办理时需要这些资料", employee.inputs, "按任务补充输入资料"),
            section("需要交付的结果", employee.outputs || employee.required_outputs, "按任务约定交付物"),
            section("审批边界", employee.approval, "涉及关键动作时提交人工审批"),
            section("禁止事项", employee.must_not, "不得越权、编造或绕过审批"),
            section("不适用范围", employee.exclude, "无额外排除项"),
            '<div class="org-profile-actions">',
            '<button class="btn btn-primary btn-sm" type="button" data-org-modal-chat="' + this.esc(employee.id) + '"' + (status === "active" ? '' : ' disabled') + '>找 ' + this.esc(label) + ' 聊聊</button>',
            '<button class="btn btn-secondary btn-sm" type="button" data-org-modal-edit="' + this.esc(employee.id) + '">调整岗位设置</button>',
            '</div>',
            '</div>',
        ].join("");
        this.openModalElement(this.el["modal"]);
        this.el["modal-body"].querySelector("[data-org-modal-chat]")?.addEventListener("click", () => {
            this.closeAllModals();
            this.chatWithOrganizationEmployee(employee.id);
        });
        this.el["modal-body"].querySelector("[data-org-modal-edit]")?.addEventListener("click", async () => {
            this.closeAllModals();
            this.agentEditorFromOrganization = true;
            await this.openAgents();
            const agent = this.agents.find((item) => item.id === employee.id);
            if (agent) await this.startAgentEditor(agent);
        });
    }

    renderOrganizationApprovalsTab() {
        const queue = Array.isArray(this.orgOverview?.approval_queue) ? this.orgOverview.approval_queue : [];
        const actionable = queue.filter((item) => item.can_review).length;
        const waitingOthers = Math.max(0, queue.length - actionable);
        const summaryText = actionable
            ? '待你确认 ' + actionable + ' 项' + (waitingOthers ? ' · 另 ' + waitingOthers + ' 项等待他人' : '')
            : (queue.length ? '共 ' + queue.length + ' 项待审批 · 当前等待他人处理' : '当前没有待审批事项');
        const head = '<div class="org-section-head"><div><h3>待我审批</h3><p>组织任务和独立决策事项统一汇总；先看超期与高风险，再核对依据作决定。</p></div><span>' + this.esc(summaryText) + '</span></div>';
        if (!queue.length) {
            if (this.orgApprovalCaseId && this.orgApprovalCase) {
                return head + this.renderOrganizationApprovalDetail() + '<div class="org-empty-state"><strong>当前没有待审批事项</strong><p>有新的事项需要你确认时，会出现在这里，并在任务列表中标记为“待我审批”。</p><button class="btn btn-secondary btn-sm" type="button" data-org-tab="runs">查看全部任务</button></div>';
            }
            return head + '<div class="org-empty-state"><strong>当前没有待审批事项</strong><p>有新的事项需要你确认时，会出现在这里，并在任务列表中标记为“待我审批”。</p><button class="btn btn-secondary btn-sm" type="button" data-org-tab="runs">查看全部任务</button></div>';
        }
        const cards = queue.map((item) => {
            const canReview = Boolean(item.can_review);
            const sourceLabel = item.source_kind === "company_run" ? "组织任务" : "决策事项";
            const selected = this.orgApprovalCaseId === item.case_id ? ' is-selected' : '';
            const due = item.sla_overdue
                ? '<span class="org-due-chip is-overdue">已超期</span>'
                : item.sla_due_at
                    ? '<span class="org-due-chip">截止 ' + this.esc(this.organizationFormatTime(item.sla_due_at)) + '</span>'
                    : '<span class="org-due-chip is-muted">未设时限</span>';
            const stepText = '第 ' + (Number(item.current_approval_step || 0) + 1) + ' / ' + Number(item.total_approval_steps || 1) + ' 步 · ' + (item.current_step_label || '人工复核');
            const actionAttr = item.run_id
                ? ' data-org-approval-run="' + this.esc(item.run_id) + '"'
                : ' data-org-approval-case="' + this.esc(item.case_id) + '"';
            const actionLabel = canReview ? '去审批' : (item.run_id ? '查看任务' : '查看详情');
            return [
                '<article class="org-approval-card risk-' + this.esc(String(item.risk_level || "medium")) + selected + '">',
                '<div class="org-approval-main">',
                '<div class="org-pill-row">',
                '<span class="org-origin-chip' + (item.source_kind === "company_run" ? ' is-run' : '') + '">' + this.esc(sourceLabel) + '</span>',
                '<span class="org-origin-chip' + (canReview ? ' is-mine' : '') + '">' + (canReview ? '待你处理' : '等待他人') + '</span>',
                '<span class="risk-chip ' + this.esc(String(item.risk_level || "medium")) + '">' + this.esc(this.organizationRiskLabel(item.risk_level)) + '</span>',
                due,
                '</div>',
                '<h4>' + this.esc(item.title || "未命名任务") + '</h4>',
                '<p>' + this.esc(stepText) + '</p>',
                '<p>提交于 ' + this.esc(this.organizationFormatTime(item.created_at)) + ' · 最近更新 ' + this.esc(this.organizationFormatTime(item.updated_at)) + '</p>',
                '</div>',
                '<button class="btn ' + (canReview ? 'btn-primary' : 'btn-secondary') + ' btn-sm" type="button"' + actionAttr + '>' + actionLabel + '</button>',
                '</article>',
            ].join("");
        }).join("");
        const detail = this.orgApprovalCaseId ? this.renderOrganizationApprovalDetail() : "";
        return head + detail + '<div class="org-approval-list">' + cards + '</div>';
    }

    renderOrganizationApprovalDetail() {
        if (!this.orgApprovalCaseId) return "";
        const queueItem = (this.orgOverview?.approval_queue || [])
            .find((item) => item.case_id === this.orgApprovalCaseId);
        const header = [
            '<div class="org-approval-detail-head">',
            '<div><p class="org-eyebrow">' + this.esc(queueItem?.source_kind === "company_run" ? "组织任务审批" : "独立决策事项") + '</p><h3>' + this.esc(this.orgApprovalCase?.title || queueItem?.title || "审批事项详情") + '</h3></div>',
            '<button class="btn btn-ghost btn-sm" type="button" data-org-approval-close>关闭详情</button>',
            '</div>',
        ].join("");
        if (this.orgApprovalCaseLoading) {
            return '<section class="org-approval-detail" id="org-approval-detail">' + header + '<div class="org-empty-state"><strong>正在读取审批材料</strong><p>正在加载完整问题、证据、审批链和审批意见。</p></div></section>';
        }
        if (this.orgApprovalCaseError) {
            return '<section class="org-approval-detail" id="org-approval-detail">' + header + '<div class="org-empty-state"><strong>审批材料读取失败</strong><p>' + this.esc(this.orgApprovalCaseError) + '</p><button class="btn btn-secondary btn-sm" type="button" data-org-approval-case="' + this.esc(this.orgApprovalCaseId) + '">重试读取</button></div></section>';
        }
        const item = this.orgApprovalCase;
        if (!item || item.id !== this.orgApprovalCaseId) {
            return '<section class="org-approval-detail" id="org-approval-detail">' + header + '<div class="org-empty-state"><strong>正在读取审批材料</strong></div></section>';
        }
        const canReview = Boolean(queueItem ? queueItem.can_review : this.orgApprovalCaseCanReview)
            && ["pending_review", "changes_requested"].includes(String(item.status || ""));
        const chain = Array.isArray(item.approval_chain) ? item.approval_chain : [];
        const totalSteps = Math.max(chain.length, Array.isArray(item.approvals) ? item.approvals.length : 0, 1);
        const currentStep = Number(item.current_approval_step || 0);
        const stepMeta = chain.find((step) => Number(step?.step) === currentStep) || chain[currentStep] || {};
        const stepLabel = stepMeta?.label || queueItem?.current_step_label || "人工复核";
        const evidenceCount = Array.isArray(item.evidence) ? item.evidence.length : 0;
        const dueText = item.sla_overdue
            ? '已超期'
            : item.sla_due_at ? '截止 ' + this.organizationFormatTime(item.sla_due_at) : '未设时限';
        const reviewForm = this.renderOrganizationCaseDecisionForm(item, canReview, stepLabel, totalSteps);
        return [
            '<section class="org-approval-detail" id="org-approval-detail">',
            header,
            '<div class="org-pill-row">',
            '<span class="status-pill ' + this.organizationTone(item.status, "case") + '">' + this.esc(this.organizationStatusLabel(item.status)) + '</span>',
            '<span class="risk-chip ' + this.esc(String(item.risk_level || "medium")) + '">' + this.esc(this.organizationRiskLabel(item.risk_level)) + '</span>',
            '<span class="org-origin-chip' + (canReview ? ' is-mine' : '') + '">' + (canReview ? '待你处理' : '等待他人') + '</span>',
            '<span class="status-pill">第 ' + (currentStep + 1) + ' / ' + totalSteps + ' 步 · ' + this.esc(stepLabel) + '</span>',
            '<span class="status-pill ' + (item.sla_overdue ? 'warn' : '') + '">' + this.esc(dueText) + '</span>',
            '</div>',
            item.question ? '<div class="org-approval-question"><span>需要决定的问题</span><p>' + this.esc(item.question) + '</p></div>' : '',
            item.event_summary ? '<div class="org-approval-section"><h4>业务背景</h4><div class="org-output-text">' + this.esc(item.event_summary) + '</div></div>' : '',
            item.impact ? '<div class="org-approval-section"><h4>影响范围</h4><div class="org-output-text">' + this.esc(item.impact) + '</div></div>' : '',
            '<div class="org-approval-section"><h4>关键依据（' + evidenceCount + ' 条）</h4>' + this.organizationEvidenceMarkup(item.evidence || []) + '</div>',
            item.recommendation ? '<div class="org-approval-section"><h4>建议方案</h4>' + this.organizationReadableText(item.recommendation, {
                previewLength: 220,
                previewLabel: "建议摘要",
                expandLabel: "查看完整建议方案",
            }) + '</div>' : '',
            item.decision_basis ? '<div class="org-approval-section"><h4>判断依据</h4><div class="org-output-text">' + this.esc(item.decision_basis) + '</div></div>' : '',
            reviewForm,
            '<div class="org-case-actions"><button class="btn btn-ghost btn-sm" type="button" data-org-open-decisions>在决策工作台查看</button></div>',
            '</section>',
        ].join("");
    }

    renderOrganizationCaseDecisionForm(item, canReview, stepLabel, totalSteps) {
        if (!canReview) {
            return '<div class="org-notice"><span>当前步骤由其他审批人处理。你可以先核对材料，待审批流转到你的权限后再作决定。</span></div>';
        }
        return [
            '<div class="org-review-box">',
            '<div class="org-review-progress"><div><strong>' + this.esc(stepLabel) + '</strong><span>第 ' + (Number(item.current_approval_step || 0) + 1) + ' / ' + totalSteps + ' 步</span></div><span>可先点选常用意见自动填入，再点击“批准”“要求补充”或“不批准”提交；要求补充或拒绝时必须写明原因。</span></div>',
            '<div class="org-review-presets" aria-label="常用审批意见（点击填入）">',
            '<button type="button" class="org-review-preset" data-org-review-preset="approve" data-org-review-text="同意按当前方案办理，涉及付款、合同、发布和外部写入时仍按约定逐项确认。">填入：同意办理</button>',
            '<button type="button" class="org-review-preset" data-org-review-preset="request_changes" data-org-review-text="请补充关键证据、责任人和验收口径，调整后重新提交。">填入：补充依据</button>',
            '<button type="button" class="org-review-preset" data-org-review-preset="reject" data-org-review-text="当前方案与我的约束或风险要求不一致，请暂缓执行。">填入：暂不执行</button>',
            '</div>',
            '<textarea class="org-review-note" data-org-review-note rows="3" maxlength="1000" placeholder="填写审批意见（要求补充或不批准时必填）">' + this.esc(this.orgReviewNote || "") + '</textarea>',
            '</div>',
            '<div class="org-case-actions">',
            '<button class="btn btn-primary btn-sm" type="button" data-org-case-action="approve" data-org-case-id="' + this.esc(item.id) + '">批准' + (totalSteps > 1 ? '本步' : '') + '</button>',
            '<button class="btn btn-secondary btn-sm" type="button" data-org-case-action="request_changes" data-org-case-id="' + this.esc(item.id) + '">要求补充</button>',
            '<button class="btn btn-ghost btn-sm" type="button" data-org-case-action="reject" data-org-case-id="' + this.esc(item.id) + '">不批准</button>',
            '</div>',
        ].join("");
    }

    renderOrganizationStructureTab() {
        const data = this.orgOverview || {};
        const levels = Array.isArray(data.levels) ? data.levels : [];
        const departments = Array.isArray(data.departments) ? data.departments : [];
        const decision = data.decision_body || {};
        const unmodeled = Array.isArray(data.unmodeled_employees) ? data.unmodeled_employees : [];
        const levelCards = levels.map((level) => (
            '<article class="org-level-card" data-level="' + this.esc(level.code) + '">' +
            '<div class="org-level-head"><strong>' + this.esc(level.name || level.code) + '</strong><span>' + Number(level.role_count || 0) + ' 个岗位</span></div>' +
            '<p>' + this.esc(level.authority || "按岗位授权和审批边界执行。") + '</p>' +
            '<div class="org-level-meta">' +
            '<span class="org-mini-chip">' + Number(level.role_count || 0) + ' 岗位</span>' +
            '<span class="org-mini-chip">' + Number(level.active_roles || 0) + ' 在岗</span>' +
            '</div>' +
            '</article>'
        )).join("");
        const decisionStatus = decision.status || (decision.staffed ? "active" : "missing");
        const decisionEmployee = decision.employee?.name
            || decision.employees?.[0]?.name
            || "未绑定数字员工";
        const committee = [
            '<section class="org-committee">',
            '<div>',
            '<div class="org-committee-head">',
            '<div><h3>' + this.esc(decision.name || "经营管理委员会") + '</h3><p>' + this.esc(decision.purpose || "受理甲方任务，确认真实意图、风险、责任部门和人工审批边界。") + '</p></div>',
            '<span class="status-pill ' + this.organizationTone(decisionStatus, "role") + '">' + this.esc(this.organizationStatusLabel(decisionStatus)) + '</span>',
            '</div>',
            '<div class="org-committee-columns">',
            '<div><h4 class="org-list-title">核心职责</h4>' + this.organizationListMarkup(decision.responsibilities || decision.tasks, "未配置职责") + '</div>',
            '<div><h4 class="org-list-title">必备输出</h4>' + this.organizationListMarkup(decision.required_outputs || decision.outputs, "未配置输出") + '</div>',
            '</div>',
            '</div>',
            '<aside class="org-committee-side">',
            '<div><h4 class="org-list-title">决策机构员工</h4><strong>' + this.esc(decisionEmployee) + '</strong></div>',
            '<div><h4 class="org-list-title">权限边界</h4><p class="org-muted">' + this.esc(decision.authority || "在岗位范围内作出受理、定责和上报决定。") + '</p></div>',
            this.renderOrganizationRoleButton(decision),
            '</aside>',
            '</section>',
        ].join("");
        const deptCards = departments.map((department) => {
            const kb = department.knowledge_base;
            const kbText = kb
                ? kb.name + ' · ' + Number(kb.doc_count || 0) + ' 文档 / ' + Number(kb.chunk_count || 0) + ' 分块'
                : "未绑定部门知识库";
            const groups = [
                ["高层领导", department.executive || []],
                ["中层领导", department.middle || []],
                ["基层岗位", department.worker || []],
            ];
            const tree = groups.map((group) => (
                '<div class="org-tree-row">' +
                '<div class="org-tree-label">' + this.esc(group[0]) + ' · ' + group[1].length + '</div>' +
                '<div class="org-role-grid">' + group[1].map((role) => this.renderOrganizationRoleButton(role)).join("") + '</div>' +
                '</div>'
            )).join("");
            return [
                '<article class="org-dept-card ' + (department.ready ? '' : 'is-incomplete') + '">',
                '<div class="org-dept-head">',
                '<div><h4>' + this.esc(department.name || department.code) + '</h4><p>' + this.esc(department.mission || "") + '</p></div>',
                '<div class="org-dept-badges">',
                '<span class="status-pill ' + (department.ready ? 'ok' : 'warn') + '">' + (department.ready ? '可运行' : '未齐备') + '</span>',
                '<span class="org-kb-badge">' + this.esc(kbText) + '</span>',
                '</div>',
                '</div>',
                '<div class="org-dept-tree">' + tree + '</div>',
                '</article>',
            ].join("");
        }).join("");
        const unmodeledPanel = unmodeled.length
            ? '<details class="org-unmodeled"><summary>查看 ' + unmodeled.length + ' 个未归档员工</summary><ul>' +
                unmodeled.map((item) => '<li>' + this.esc(item.name || item.id) + ' · ' + this.esc(item.role_code || "无岗位编码") + ' · ' + this.esc(item.reason || "未归档") + '</li>').join("") +
                '</ul></details>'
            : "";
        return [
            '<section class="org-section">',
            '<div class="org-section-head"><div><h3>四层治理结构</h3><p>决策层定责、高层设计、中层派发与验收、基层执行并引用证据。</p></div><span>' + levels.length + ' 个层级</span></div>',
            '<div class="org-level-grid">' + levelCards + '</div>',
            '</section>',
            '<section class="org-section" style="margin-top:16px">',
            '<div class="org-section-head"><div><h3>经营管理委员会</h3><p>每个甲方任务首先进入决策层，形成清晰的责任链与人工审批边界。</p></div><span>决策层根节点</span></div>',
            committee,
            '</section>',
            '<section class="org-section" style="margin-top:16px">',
            '<div class="org-section-head"><div><h3>部门与岗位编制</h3><p>7 个职能部门，每个岗位都绑定员工、知识库、权限范围与汇报关系。</p></div><span>' + departments.length + ' 个部门</span></div>',
            '<div class="org-dept-grid">' + deptCards + '</div>',
            '</section>',
            unmodeledPanel,
        ].join("");
    }

    renderOrganizationRoleButton(role) {
        if (!role || !role.role_code) return "";
        const status = role.status || (role.staffed ? "active" : "missing");
        const employees = Array.isArray(role.employees) ? role.employees : (role.employee ? [role.employee] : []);
        const employeeName = employees.length
            ? (employees.length > 1 ? employees[0].name + " 等 " + employees.length + " 人" : employees[0].name)
            : "未绑定员工";
        return [
            '<button class="org-role-chip is-' + this.esc(status) + '" type="button" data-org-role="' + this.esc(role.role_code) + '" title="查看岗位职责、权限与绑定员工">',
            '<strong>' + this.esc(role.name || role.role_code) + '</strong>',
            '<small>' + this.esc(employeeName) + '</small>',
            '<span class="org-role-state">' + this.esc(this.organizationStatusLabel(status)) + '</span>',
            '</button>',
        ].join("");
    }

    openOrganizationRole(roleCode) {
        const data = this.orgOverview || {};
        const roles = Array.isArray(data.roles) ? data.roles : [];
        const role = roles.find((item) => item.role_code === roleCode)
            || (data.decision_body?.role_code === roleCode ? data.decision_body : null);
        if (!role) return;
        const employees = Array.isArray(role.employees)
            ? role.employees
            : (role.employee ? [role.employee] : []);
        const employeeText = employees.length
            ? employees.map((item) => item.name + (item.kb_name ? " · " + item.kb_name : "")).join("；")
            : "待部署";
        const status = role.status || (role.staffed ? "active" : "missing");
        const scalarFields = [
            ["岗位编码", role.role_code || "—"],
            ["所属部门", role.department_name || role.department_code || "公司"],
            ["治理层级", role.level_name || this.organizationLevelLabel(role.level)],
            ["汇报对象", role.reports_to_name || role.reports_to || "—"],
            ["绑定员工", employeeText],
            ["岗位状态", this.organizationStatusLabel(status)],
        ];
        const fieldMarkup = scalarFields.map((field) => (
            '<div class="org-role-detail-field"><span>' + this.esc(field[0]) + '</span><strong>' + this.esc(field[1]) + '</strong></div>'
        )).join("");
        const sections = [
            ["岗位使命", role.purpose || role.authority, "未配置岗位使命"],
            ["主要职责", role.responsibilities || role.tasks, "未配置职责"],
            ["输入资料", role.inputs, "未配置输入"],
            ["必须输出", role.required_outputs || role.outputs, "未配置输出"],
            ["审批边界", role.approval, "无额外审批要求"],
            ["授权范围", role.authority, "按层级通用授权执行"],
            ["禁止事项", role.must_not, "未配置禁止事项"],
            ["不适用范围", role.exclude, "无额外排除项"],
        ].map((section) => {
            const value = section[1];
            const isList = Array.isArray(value);
            const body = isList
                ? this.organizationListMarkup(value, section[2])
                : '<p>' + this.esc(value || section[2]) + '</p>';
            return '<section class="org-role-detail-section"><h4>' + this.esc(section[0]) + '</h4>' + body + '</section>';
        }).join("");
        this.el["modal-title"].textContent = (role.name || role.role_code) + " · 岗位说明";
        this.el["modal-body"].innerHTML = [
            '<div class="org-role-detail">',
            '<div class="org-role-detail-hero">',
            '<span class="status-pill ' + this.organizationTone(status, "role") + '">' + this.esc(this.organizationStatusLabel(status)) + '</span>',
            '<h3>' + this.esc(role.name || role.role_code) + '</h3>',
            '<p>' + this.esc(role.purpose || role.authority || "此岗位按公司运行模型承担对应层级责任。") + '</p>',
            '</div>',
            '<div class="org-role-detail-grid">' + fieldMarkup + '</div>',
            sections,
            '</div>',
        ].join("");
        this.el["modal-body"].style.fontFamily = "";
        this.openModalElement(this.el["modal"]);
    }

    renderOrganizationRunsTab() {
        const runs = this.orgOverview?.recent_runs || [];
        const filters = [
            ["all", "全部状态"],
            ["active", "正在办理"],
            ["review", "待我审批"],
            ["succeeded", "已完成"],
            ["cancelled", "已取消"],
        ].map((item) => '<option value="' + item[0] + '"' + (this.orgRunFilter === item[0] ? ' selected' : '') + '>' + item[1] + '</option>').join("");
        return [
            '<div class="org-runs-layout' + (this.orgDetailPaneOpen ? ' is-detail-open' : '') + '">',
            '<aside class="org-run-panel">',
            '<div class="org-run-panel-head"><strong>任务列表</strong><span id="org-run-count">显示 ' + this.filteredOrganizationRuns().length + ' / ' + runs.length + '</span></div>',
            '<div class="org-run-filter-bar">',
            '<input type="search" data-org-run-search value="' + this.esc(this.orgRunQuery) + '" placeholder="搜索任务名称或要求" aria-label="搜索任务">',
            '<select data-org-run-filter aria-label="按任务状态筛选">' + filters + '</select>',
            '</div>',
            '<div id="org-run-list" class="org-run-list">' + this.renderOrganizationRunList() + '</div>',
            '</aside>',
            '<section class="org-run-stage" id="org-run-detail">' + this.renderOrganizationRunDetail() + '</section>',
            '</div>',
        ].join("");
    }

    filteredOrganizationRuns() {
        const runs = Array.isArray(this.orgOverview?.recent_runs) ? this.orgOverview.recent_runs : [];
        const query = String(this.orgRunQuery || "").trim().toLowerCase();
        return runs.filter((run) => {
            const status = this.organizationRunDisplayStatus(run);
            const filter = this.orgRunFilter || "all";
            if (filter === "active" && !["pending", "running", "paused"].includes(status)) return false;
            if (filter === "review" && !["pending_review", "changes_requested"].includes(status)) return false;
            if (filter === "succeeded" && !["succeeded", "approved"].includes(status)) return false;
            if (filter === "cancelled" && status !== "cancelled") return false;
            if (!query) return true;
            return [run.title, run.question, run.case_status, run.risk_level]
                .join(" ").toLowerCase().includes(query);
        });
    }

    renderOrganizationRunList() {
        const allRuns = this.orgOverview?.recent_runs || [];
        const runs = this.filteredOrganizationRuns();
        if (!allRuns.length) {
            return [
                '<div class="org-empty-state">',
                '<strong>还没有办理记录</strong>',
                '<p>在下方写下目标、期限和验收要求，系统会自动安排对应岗位逐层办理。</p>',
                '</div>',
            ].join("");
        }
        if (!runs.length) {
            return '<div class="org-empty-state"><strong>没有符合条件的任务</strong><p>换一个关键词或状态再试试。</p><button class="btn btn-secondary btn-sm" type="button" data-org-clear-run-filters>清除筛选</button></div>';
        }
        return runs.map((run) => {
            const progress = Math.max(0, Math.min(100, Math.round(Number(run.progress || 0) * 100)));
            const active = run.id === this.orgSelectedRunId ? ' is-active' : '';
            const displayStatus = this.organizationRunDisplayStatus(run);
            return [
                '<button class="org-run-item' + active + '" type="button" data-org-run="' + this.esc(run.id) + '">',
                '<span class="org-run-item-top">',
                '<strong>' + this.esc(run.title || "未命名任务") + '</strong>',
                '<span class="status-pill ' + this.organizationRunTone(run) + '">' + this.esc(this.organizationStatusLabel(displayStatus)) + '</span>',
                '</span>',
                '<span class="org-run-item-meta">',
                '<span>' + this.esc(this.organizationFormatTime(run.created_at)) + '</span>',
                '<span>' + Number(run.succeeded_tasks || 0) + '/' + Number(run.task_count || 0) + ' 节点完成</span>',
                ["pending_review", "changes_requested"].includes(displayStatus) ? '<span>等待你确认</span>' : '<span>' + progress + '%</span>',
                '</span>',
                '<span class="org-progress-track"><span style="width:' + progress + '%"></span></span>',
                '</button>',
            ].join("");
        }).join("");
    }

    renderOrganizationRunDetail() {
        const suggestions = [
            "请在本周五前审阅这份采购合同，重点核对付款、验收、违约责任和保密条款，并列出需要我确认的风险。",
            "请整理本月客户投诉与重复咨询，找出前三个高频问题，给出客服 FAQ 更新清单和验收标准。",
            "请核对本月部门费用与采购预算的异常项，说明金额、原因、责任人，并列出需要人工审批的付款事项。",
            "请根据本周项目进展生成管理层周报，写明已完成事项、延期风险、下一步负责人和需要我协调的问题。",
        ];
        if (!this.orgSelectedRunId) {
            return [
                '<div class="org-empty-state">',
                '<strong>选择一项任务查看办理进度</strong>',
                '<p>也可以先把示例要求填入输入框，再按实际情况补充期限、预算或验收标准。</p>',
                '<div class="org-suggestion-list">',
                suggestions.map((text) => '<button class="org-suggestion" type="button" data-org-suggestion="' + this.esc(text) + '">' + this.esc(text) + '</button>').join(""),
                '</div>',
                '</div>',
            ].join("");
        }
        if (this.orgRunError) {
            return [
                '<div class="org-empty-state">',
                '<strong>任务详情读取失败</strong>',
                '<p>' + this.esc(this.orgRunError) + '</p>',
                '<button class="btn btn-secondary btn-sm" type="button" data-org-run="' + this.esc(this.orgSelectedRunId) + '">重试读取</button>',
                '</div>',
            ].join("");
        }
        const run = this.orgRun;
        if (!run || run.id !== this.orgSelectedRunId) {
            return '<div class="org-empty-state"><strong>正在读取任务详情</strong><p>正在加载节点、依赖、产出和审批状态。</p></div>';
        }
        const status = run.status || "pending";
        const terminal = ["succeeded", "failed", "cancelled"].includes(status);
        const displayStatus = this.organizationRunDisplayStatus(run);
        const progress = Math.max(0, Math.min(100, Math.round(Number(run.progress || 0) * 100)));
        const tasks = Array.isArray(run.tasks) ? run.tasks : [];
        const hierarchy = Array.isArray(run.hierarchy) ? run.hierarchy : [];
        const succeededTasks = tasks.filter((task) => task.status === "succeeded").length;
        const requiresApproval = run.input?.requires_approval !== false;
        const riskLevel = String(run.risk_level || "medium").toLowerCase();
        const departmentNames = hierarchy.map((item) => item.name || item.department_name || item.code || item.department_code).filter(Boolean);
        const casePanel = this.renderOrganizationCasePanel();
        const caseFirst = displayStatus === "pending_review";
        const controls = [];
        if (status === "paused") {
            controls.push('<button class="btn btn-primary btn-sm" type="button" data-org-action="resume" data-org-run-id="' + this.esc(run.id) + '">继续执行</button>');
        } else if (status === "failed") {
            controls.push('<button class="btn btn-primary btn-sm" type="button" data-org-action="retry" data-org-run-id="' + this.esc(run.id) + '">重试失败节点</button>');
        } else if (!terminal) {
            controls.push('<button class="btn btn-secondary btn-sm" type="button" data-org-action="pause" data-org-run-id="' + this.esc(run.id) + '">暂停</button>');
        }
        if (!terminal) {
            controls.push('<button class="btn btn-ghost btn-sm" type="button" data-org-action="cancel" data-org-run-id="' + this.esc(run.id) + '">取消任务</button>');
        }
        const groups = [
            { code: "decision", name: "决策层" },
            { code: "executive", name: "高层领导" },
            { code: "middle", name: "中层领导" },
            { code: "worker", name: "基层岗位" },
        ];
        const dag = groups.map((group, index) => {
            const groupTasks = tasks.filter((task) => this.organizationTaskLevel(task) === group.code);
            const groupSucceeded = groupTasks.filter((task) => task.status === "succeeded").length;
            const groupNeedsAttention = groupTasks.some((task) => ["failed", "paused", "blocked", "running", "ready", "pending"].includes(task.status));
            const open = groupTasks.length > 0 && (index === 0 || groupNeedsAttention);
            const cards = groupTasks.length
                ? groupTasks.map((task) => this.renderOrganizationTaskCard(task)).join("")
                : '<p class="org-muted">本层暂无节点</p>';
            return [
                '<details class="org-dag-level"' + (open ? ' open' : '') + '>',
                '<summary class="org-dag-level-head"><strong>' + this.esc(group.name) + '</strong><span>' + groupSucceeded + '/' + groupTasks.length + ' 已完成 · 展开核对</span></summary>',
                '<div class="org-task-list">' + cards + '</div>',
                '</details>',
            ].join("");
        }).join("");
        let nextAction = "";
        if (displayStatus === "pending_review") {
            nextAction = '<div class="org-next-action is-warn"><strong>需要你确认</strong><span>岗位已经完成交付，请在下方审阅依据并批准、要求补充或拒绝。</span></div>';
        } else if (["pending", "running"].includes(status)) {
            nextAction = '<div class="org-next-action is-info"><strong>正在办理</strong><span>组织正在按责任链推进，完成后会进入验收与人工确认环节。</span></div>';
        } else if (status === "paused") {
            nextAction = '<div class="org-next-action is-warn"><strong>任务已暂停</strong><span>当前不会继续推进，点击“继续执行”即可恢复。</span></div>';
        } else if (status === "failed") {
            nextAction = '<div class="org-next-action is-bad"><strong>办理受阻</strong><span>请先查看失败节点的原因，修复后再重试。</span></div>';
        } else if (status === "cancelled") {
            nextAction = '<div class="org-next-action"><strong>任务已取消</strong><span>已完成的办理记录会保留，便于之后核对或重新发起。</span></div>';
        } else if (run.case_status === "approved") {
            nextAction = '<div class="org-next-action is-ok"><strong>已确认</strong><span>这项任务的人工审批已完成，后续动作按审批范围继续。</span></div>';
        }
        return [
            '<button class="btn btn-ghost btn-sm org-mobile-back" type="button" data-org-back-runs>返回任务列表</button>',
            '<div class="org-run-head">',
            '<div>',
            '<p class="org-run-kicker">创建于 ' + this.esc(this.organizationFormatTime(run.created_at)) + ' · 最近更新 ' + this.esc(this.organizationFormatTime(run.updated_at)) + '</p>',
            '<h3>' + this.esc(run.title || "未命名任务") + '</h3>',
            '</div>',
            '<div class="org-run-actions">' + controls.join("") + '</div>',
            '</div>',
            '<div class="org-pill-row">',
            '<span class="status-pill ' + this.organizationRunTone(run) + '">' + this.esc(this.organizationStatusLabel(displayStatus)) + '</span>',
            '<span class="status-pill info">' + progress + '%</span>',
            '<span class="risk-chip ' + this.esc(riskLevel) + '">' + this.esc(this.organizationRiskLabel(riskLevel)) + '</span>',
            '<span class="status-pill ' + (requiresApproval ? 'warn' : '') + '">' + (requiresApproval ? '关键动作需我确认' : '无需人工确认') + '</span>',
            run.stage ? '<span class="status-pill">' + this.esc(this.organizationRunStageLabel(run.stage)) + '</span>' : '',
            run.case_id ? '<span class="status-pill info">已生成审批事项</span>' : '',
            '</div>',
            nextAction,
            caseFirst ? casePanel : '',
            '<div class="org-run-progress">',
            '<div class="org-run-progress-meta"><span>进度 ' + progress + '%</span><span>' + succeededTasks + '/' + tasks.length + ' 节点完成</span></div>',
            '<div class="org-progress-track"><span style="width:' + progress + '%"></span></div>',
            '</div>',
            '<p class="org-run-question"><strong>你的要求</strong> ' + this.esc(run.question || "未记录任务要求") + '</p>',
            run.error_summary ? '<div class="org-notice is-bad" style="margin-top:12px"><span>' + this.esc(run.error_summary) + '</span></div>' : '',
            '<div class="org-meta-grid">',
            '<div class="org-meta-item"><span>责任部门</span><strong>' + this.esc(departmentNames.length ? departmentNames.join("、") : "等待决策层确认") + '</strong></div>',
            '<div class="org-meta-item"><span>协同岗位节点</span><strong>' + tasks.length + ' 个</strong></div>',
            '<div class="org-meta-item"><span>更新时间</span><strong>' + this.esc(this.organizationFormatTime(run.updated_at)) + '</strong></div>',
            '<div class="org-meta-item"><span>任务来源</span><strong>公司协同任务</strong></div>',
            '</div>',
            '<div class="org-flow-head"><h4>办理过程</h4><span>默认展开需要关注的一层，其他层级可展开核对</span></div>',
            '<div class="org-dag-grid">' + dag + '</div>',
            this.renderOrganizationOutput(run, {
                hideRecommendation: caseFirst && Boolean(this.orgCase?.recommendation),
            }),
            caseFirst ? '' : casePanel,
        ].join("");
    }

    organizationTaskLevel(task) {
        if (task.level) return String(task.level);
        const stage = task.stage || "";
        if (["D1", "D2", "D3"].includes(stage)) return "decision";
        if (["E1", "E2", "E3"].includes(stage)) return "executive";
        if (["P1", "M1"].includes(stage)) return "middle";
        return "worker";
    }

    renderOrganizationTaskCard(task) {
        const stage = task.stage || String(task.kind || "TASK").split(":").pop();
        const stageName = this.organizationStageLabel(stage);
        const status = task.status || "pending";
        const deps = Array.isArray(task.dependencies) ? task.dependencies : [];
        const depText = deps.length
            ? "需要先完成 " + deps.length + " 个前置节点"
            : "无需等待前置节点";
        const cycle = Number(task.cycle || 0);
        const instruction = task.task || "未记录任务说明";
        const output = task.output_text || "";
        const evidence = Array.isArray(task.evidence) ? task.evidence : [];
        const error = task.error_summary || "";
        const open = ["failed", "blocked"].includes(status) ? " open" : "";
        const agentLabel = this.organizationEmployeeName({ name: task.agent_name || task.agent_id || "未分配岗位" });
        const emptyOutput = ["pending", "ready"].includes(status)
            ? "这个岗位还没有开始办理。"
            : status === "running"
                ? "正在办理，完成后会显示交付内容。"
                : status === "succeeded"
                    ? "节点已完成，但没有留下可展示的文本。"
                    : "当前没有可展示的交付内容。";
        return [
            '<article class="org-task-card is-' + this.esc(status) + '">',
            '<div class="org-task-head">',
            '<span class="org-task-order">第 ' + (Number(task.position || 0) + 1) + ' 项</span>',
            '<strong>' + this.esc(stageName) + '</strong>',
            '<span class="status-pill ' + this.organizationTone(status, "run") + '">' + this.esc(this.organizationStatusLabel(status)) + '</span>',
            '</div>',
            '<div class="org-task-meta">' + this.esc(agentLabel) + ' · ' + this.esc(task.department_name || task.department_code || "公司") + '</div>',
            '<div class="org-task-deps">' + this.esc(depText) + (cycle > 0 ? ' · 第 ' + cycle + ' 轮返工' : '') + '</div>',
            '<p class="org-task-instruction">' + this.esc(instruction) + '</p>',
            error ? '<p class="org-task-error">' + this.esc(error) + '</p>' : '',
            '<details class="org-task-details" data-org-task-detail="' + this.esc(task.id || task.position) + '"' + open + '>',
            '<summary>查看办理记录、交付与依据</summary>',
            '<div class="org-task-detail-block"><span>办理要求（流程节点 ' + this.esc(stage) + '）</span><div class="org-output-text">' + this.esc(instruction) + '</div></div>',
            '<div class="org-task-detail-block"><span>岗位交付</span><div class="org-output-text">' + this.esc(output || emptyOutput) + '</div></div>',
            '<div class="org-task-detail-block"><span>引用与依据</span>' + this.organizationEvidenceMarkup(evidence) + '</div>',
            '</details>',
            '</article>',
        ].join("");
    }

    organizationEvidenceMarkup(evidence) {
        if (!Array.isArray(evidence) || !evidence.length) {
            return '<p class="org-muted">本节点没有记录引用来源</p>';
        }
        const rows = evidence.slice(0, 12).map((item) => {
            if (item == null) return "";
            if (typeof item === "string") {
                return '<li><strong>引用来源</strong><span>' + this.esc(item) + '</span></li>';
            }
            if (typeof item !== "object") {
                return '<li><strong>证据</strong><span>' + this.esc(String(item)) + '</span></li>';
            }
            const title = item.title || item.source || item.citation || item.document_title || item.kb_name || item.source_name || "引用来源";
            const quote = item.quote || item.snippet || item.text || item.content || item.excerpt || "";
            const extras = [];
            if (item.page != null) extras.push("第 " + item.page + " 页");
            if (item.score != null) extras.push("相关度 " + item.score);
            const detail = [quote, extras.join(" · ")].filter(Boolean).join(" · ");
            const fallback = detail || JSON.stringify(item).slice(0, 600);
            return '<li><strong>' + this.esc(title) + '</strong><span>' + this.esc(fallback) + '</span></li>';
        }).filter(Boolean).join("");
        return '<ul class="org-evidence-list">' + rows + '</ul>';
    }

    renderOrganizationOutput(run, { hideRecommendation = false } = {}) {
        const output = run.output && typeof run.output === "object" ? run.output : {};
        const recommendation = typeof output.recommendation === "string" ? output.recommendation : "";
        const conflicts = Array.isArray(run.conflicts)
            ? run.conflicts
            : (Array.isArray(output.conflicts) ? output.conflicts : []);
        const findings = Array.isArray(output.findings) ? output.findings : [];
        const evidenceCount = Number(output.evidence_count || 0);
        if (!recommendation && !conflicts.length && !findings.length) return "";
        const summary = [
            "汇总 " + findings.length + " 个岗位结论",
            "引用 " + evidenceCount + " 条依据",
            conflicts.length ? "有 " + conflicts.length + " 项风险需要你确认" : "未发现需要额外升级的冲突",
        ].join(" · ");
        return [
            '<section class="org-final-output">',
            '<h4>组织建议</h4>',
            !hideRecommendation && recommendation
                ? this.organizationReadableText(recommendation, {
                    previewLength: 200,
                    previewLabel: "组织建议摘要",
                    expandLabel: "查看完整组织建议",
                })
                : (!hideRecommendation ? '<p>任务已经汇总，但尚未形成可展示的最终建议。</p>' : ''),
            '<p>' + this.esc(summary) + '</p>',
            conflicts.length ? '<div class="org-notice is-bad"><span>岗位意见存在分歧或风险升级，实际执行前必须由你复核。</span></div>' : '',
            '</section>',
        ].join("");
    }

    organizationReadableText(text, {
        previewLength = 180,
        previewLabel = "内容摘要",
        expandLabel = "查看完整原文",
    } = {}) {
        const raw = String(text || "").trim();
        if (!raw) return "";
        const chars = Array.from(raw);
        if (chars.length <= previewLength) {
            return '<div class="org-output-text">' + this.esc(raw) + '</div>';
        }
        const normalized = raw.replace(/\s+/g, " ").trim();
        const normalizedChars = Array.from(normalized);
        const preview = normalizedChars.slice(0, previewLength).join("").trim();
        return [
            '<div class="org-case-brief"><span>' + this.esc(previewLabel) + '</span><p>' + this.esc(preview + "…") + '</p></div>',
            '<details class="org-case-fulltext"><summary>' + this.esc(expandLabel) + '（共 ' + chars.length + ' 字）</summary>',
            '<div class="org-output-text">' + this.esc(raw) + '</div>',
            '</details>',
        ].join("");
    }

    renderOrganizationCasePanel() {
        const caseId = this.orgRun?.case_id;
        if (!caseId) return "";
        const item = this.orgCase;
        if (!item || item.id !== caseId) {
            return '<section class="org-case-card"><p class="org-muted">正在加载关联决策案例与审批链…</p></section>';
        }
        if (item._error) {
            return '<section class="org-case-card"><p class="org-muted">关联案例加载失败：' + this.esc(item._error) + '</p></section>';
        }
        const status = item.status || "pending_review";
        const canReview = ["pending_review", "changes_requested"].includes(status);
        const evidenceCount = Array.isArray(item.evidence) ? item.evidence.length : 0;
        const recommendation = item.recommendation || "";
        const fallbackRecommendation = recommendation.includes("系统未返回可通过安全校验的生成式结论")
            || recommendation.includes("生成式建议未通过引用或事实校验");
        const chain = Array.isArray(item.approval_chain) ? item.approval_chain : [];
        const currentStep = Number(item.current_approval_step || 0);
        const totalSteps = Math.max(chain.length, Array.isArray(item.approvals) ? item.approvals.length : 0, 1);
        const stepMeta = chain.find((step) => Number(step?.step) === currentStep) || chain[currentStep] || {};
        const stepLabel = stepMeta?.label || "人工复核";
        const actions = [];
        if (canReview) {
            actions.push('<button class="btn btn-primary btn-sm" type="button" data-org-case-action="approve" data-org-case-id="' + this.esc(item.id) + '">批准' + (totalSteps > 1 ? '本步' : '') + '</button>');
            actions.push('<button class="btn btn-secondary btn-sm" type="button" data-org-case-action="request_changes" data-org-case-id="' + this.esc(item.id) + '">要求补充</button>');
            actions.push('<button class="btn btn-ghost btn-sm" type="button" data-org-case-action="reject" data-org-case-id="' + this.esc(item.id) + '">不批准</button>');
        }
        actions.push('<button class="btn btn-ghost btn-sm" type="button" data-org-open-decisions>在决策工作台查看</button>');
        const reviewForm = canReview ? [
            '<div class="org-review-box">',
            '<div class="org-review-progress"><div><strong>' + this.esc(stepLabel) + '</strong><span>第 ' + (currentStep + 1) + ' / ' + totalSteps + ' 步</span></div><span>可先点选常用意见自动填入，再点击“批准”“要求补充”或“不批准”提交；要求补充或拒绝时必须写明原因。</span></div>',
            '<div class="org-review-presets" aria-label="常用审批意见（点击填入）">',
            '<button type="button" class="org-review-preset" data-org-review-preset="approve" data-org-review-text="同意按当前交付办理，涉及付款、合同、发布和外部写入时仍按约定逐项确认。">填入：同意办理</button>',
            '<button type="button" class="org-review-preset" data-org-review-preset="request_changes" data-org-review-text="请补充关键证据、责任人和验收口径，调整后重新提交。">填入：补充依据</button>',
            '<button type="button" class="org-review-preset" data-org-review-preset="reject" data-org-review-text="当前方案与我的约束或风险要求不一致，请暂缓执行。">填入：暂不执行</button>',
            '</div>',
            '<textarea class="org-review-note" data-org-review-note rows="3" maxlength="1000" placeholder="填写审批意见（要求补充或不批准时必填）">' + this.esc(this.orgReviewNote || "") + '</textarea>',
            '</div>',
        ].join("") : "";
        return [
            '<section class="org-case-card">',
            '<div class="org-case-head">',
            '<div><strong>需要你确认的事项</strong><p>' + this.esc(item.title || this.orgRun.title || "") + '</p></div>',
            '<span class="status-pill ' + this.organizationTone(status, "case") + '">' + this.esc(this.organizationStatusLabel(status)) + '</span>',
            '</div>',
            '<div class="org-pill-row">',
            '<span class="status-pill">' + this.esc(this.organizationRiskLabel(item.risk_level || this.orgRun.risk_level || "medium")) + '</span>',
            '<span class="status-pill">依据 ' + evidenceCount + ' 条</span>',
            item.current_approval_step != null ? '<span class="status-pill">' + this.esc(stepLabel) + '</span>' : '',
            '</div>',
            fallbackRecommendation
                ? '<div class="org-notice"><span>本次汇总没有获得通过校验的生成式结论，下方展示的是岗位依据摘录。请先核对依据，必要时要求补充或暂不执行。</span></div>'
                : '',
            recommendation
                ? '<div class="org-case-recommendation"><h5>岗位汇总原文</h5>' + this.organizationReadableText(recommendation, {
                    previewLength: 160,
                    previewLabel: "审批参考摘要",
                    expandLabel: "查看完整审批依据",
                }) + '</div>'
                : '',
            reviewForm,
            '<div class="org-case-actions">' + actions.join("") + '</div>',
            '</section>',
        ].join("");
    }

    replaceOrganizationRunPanels() {
        const detail = document.getElementById("org-run-detail");
        const list = document.getElementById("org-run-list");
        if (!detail && !list) return;
        const openTaskIds = new Set();
        if (detail) {
            detail.querySelectorAll("details[data-org-task-detail][open]").forEach((element) => {
                openTaskIds.add(element.dataset.orgTaskDetail);
            });
        }
        const detailScroll = detail ? detail.scrollTop : 0;
        const listScroll = list ? list.scrollTop : 0;
        if (list) {
            list.innerHTML = this.renderOrganizationRunList();
            list.scrollTop = listScroll;
        }
        const count = document.getElementById("org-run-count");
        if (count) {
            const total = (this.orgOverview?.recent_runs || []).length;
            count.textContent = "显示 " + this.filteredOrganizationRuns().length + " / " + total;
        }
        document.querySelector(".org-runs-layout")?.classList.toggle("is-detail-open", Boolean(this.orgDetailPaneOpen));
        if (detail) {
            detail.innerHTML = this.renderOrganizationRunDetail();
            detail.querySelectorAll("details[data-org-task-detail]").forEach((element) => {
                if (openTaskIds.has(element.dataset.orgTaskDetail)) element.open = true;
            });
            detail.scrollTop = detailScroll;
        }
    }

    async selectOrganizationRun(runId, { focusCase = false } = {}) {
        if (!runId) return;
        this.stopOrganizationPolling();
        if (this.orgSelectedRunId !== runId) this.orgReviewNote = "";
        this.orgSelectedRunId = runId;
        this.orgDetailPaneOpen = true;
        this.orgPendingFocusCase = Boolean(focusCase);
        if (!this.orgRun || this.orgRun.id !== runId) {
            this.orgRun = null;
            this.orgCase = null;
        }
        this.orgRunError = "";
        this.orgTab = "runs";
        this.renderOrganizationWorkspace();
        await this.fetchOrganizationRun(runId, { refreshOverviewOnTerminal: false });
        if (this.orgPendingFocusCase) {
            this.orgPendingFocusCase = false;
            requestAnimationFrame(() => {
                const target = window.innerWidth <= 900
                    ? document.querySelector("#org-run-detail")
                    : document.querySelector("#org-run-detail .org-case-card");
                target?.scrollIntoView({ behavior: "smooth", block: "start" });
            });
        }
    }

    async fetchOrganizationRun(runId, { refreshOverviewOnTerminal = true } = {}) {
        if (!runId) return;
        try {
            const run = await this.api("/collaboration-runs/" + encodeURIComponent(runId));
            if (this.orgSelectedRunId !== runId) return;
            const previous = this.orgRun;
            const wasActive = Boolean(previous && ["pending", "running"].includes(previous.status));
            this.orgRun = run;
            this.orgRunError = "";
            if (run.case_id) {
                if (!this.orgCase || this.orgCase.id !== run.case_id) {
                    await this.fetchOrganizationCase(run.case_id);
                }
            } else {
                this.orgCase = null;
            }
            this.replaceOrganizationRunPanels();
            if (!this.companyMode || this.orgTab !== "runs" || this.orgSelectedRunId !== runId) {
                this.stopOrganizationPolling();
                return;
            }
            if (["pending", "running"].includes(run.status)) {
                this.startOrganizationRunPolling(runId);
            } else {
                this.stopOrganizationPolling();
                if (refreshOverviewOnTerminal && wasActive && ["succeeded", "failed", "cancelled"].includes(run.status)) {
                    await this.refreshOrganizationOverviewSilently();
                }
            }
        } catch (error) {
            if (this.orgSelectedRunId !== runId) return;
            this.orgRunError = error.message || "任务详情读取失败";
            this.stopOrganizationPolling();
            this.replaceOrganizationRunPanels();
        }
    }

    async fetchOrganizationCase(caseId) {
        if (!caseId) return null;
        try {
            const item = await this.api("/decision-cases/" + encodeURIComponent(caseId));
            if (this.orgRun?.case_id !== caseId) return null;
            this.orgCase = item;
            return item;
        } catch (error) {
            if (this.orgRun?.case_id === caseId) {
                this.orgCase = { id: caseId, status: "unknown", _error: error.message || "读取失败" };
            }
            return null;
        }
    }

    async selectOrganizationApprovalCase(caseId) {
        if (!caseId) return;
        const queueItem = (this.orgOverview?.approval_queue || [])
            .find((item) => item.case_id === caseId);
        this.orgApprovalCaseId = caseId;
        this.orgApprovalCase = null;
        this.orgApprovalCaseError = "";
        this.orgApprovalCaseLoading = true;
        this.orgApprovalCaseCanReview = Boolean(queueItem?.can_review);
        this.orgReviewNote = "";
        this.orgTab = "approvals";
        this.renderOrganizationWorkspace();
        try {
            const item = await this.api("/decision-cases/" + encodeURIComponent(caseId));
            if (this.orgApprovalCaseId !== caseId) return;
            this.orgApprovalCase = item;
        } catch (error) {
            if (this.orgApprovalCaseId !== caseId) return;
            this.orgApprovalCaseError = error.message || "审批材料读取失败";
        } finally {
            if (this.orgApprovalCaseId === caseId) {
                this.orgApprovalCaseLoading = false;
                this.renderOrganizationWorkspace();
                requestAnimationFrame(() => {
                    document.getElementById("org-approval-detail")?.scrollIntoView({
                        behavior: "smooth",
                        block: "start",
                    });
                });
            }
        }
    }

    startOrganizationRunPolling(runId) {
        this.stopOrganizationPolling();
        if (!runId || !this.companyMode || this.orgTab !== "runs") return;
        this.orgPollRunId = runId;
        this.orgPollTimer = setTimeout(async () => {
            this.orgPollTimer = null;
            if (this.orgPollRunId !== runId) return;
            if (!this.companyMode || this.orgTab !== "runs" || this.orgSelectedRunId !== runId) return;
            await this.fetchOrganizationRun(runId);
        }, 1600);
    }

    async controlOrganizationRun(runId, action) {
        if (!runId || !action) return;
        if (action === "cancel" && !window.confirm("确定取消这项任务吗？尚未开始的节点会停止办理，已完成的记录会保留。")) return;
        try {
            const updated = await this.api("/collaboration-runs/" + encodeURIComponent(runId) + "/" + action, {
                method: "POST",
            });
            if (this.orgSelectedRunId === runId) {
                this.orgRun = updated;
                if (updated.case_id && (!this.orgCase || this.orgCase.id !== updated.case_id)) {
                    await this.fetchOrganizationCase(updated.case_id);
                }
                this.replaceOrganizationRunPanels();
                if (["pending", "running"].includes(updated.status)) {
                    this.startOrganizationRunPolling(runId);
                } else {
                    this.stopOrganizationPolling();
                }
            }
            this.showAlert("任务已更新为：" + this.organizationStatusLabel(updated.status), "success");
            await this.refreshOrganizationOverviewSilently();
        } catch (error) {
            this.showAlert("任务操作失败：" + error.message, "error");
        }
    }

    async reviewOrganizationCase(caseId, action) {
        if (!caseId || !action) return;
        const actionLabels = { approve: "批准", request_changes: "要求补充", reject: "不批准" };
        const noteInput = document.querySelector("[data-org-review-note]");
        const note = String((noteInput instanceof HTMLTextAreaElement ? noteInput.value : this.orgReviewNote) || "").trim();
        if (action !== "approve" && !note) {
            this.showAlert("请先写明需要补充什么，或为什么不批准", "error");
            noteInput?.focus();
            return;
        }
        try {
            const updated = await this.api("/decision-cases/" + encodeURIComponent(caseId) + "/review", {
                method: "POST",
                body: { action, note },
            });
            this.orgCase = updated;
            if (this.orgApprovalCaseId === caseId) {
                this.orgApprovalCase = updated;
                if (["pending_review", "changes_requested"].includes(String(updated.status || ""))) {
                    this.orgApprovalCaseCanReview = true;
                } else {
                    this.orgApprovalCaseId = null;
                    this.orgApprovalCase = null;
                    this.orgApprovalCaseCanReview = false;
                }
            }
            this.orgReviewNote = "";
            if (this.orgTab === "runs") this.replaceOrganizationRunPanels();
            else this.renderOrganizationWorkspace();
            this.showAlert("审批已提交：" + (actionLabels[action] || "已处理"), "success");
            if (document.querySelector(".modal.active #decisions-content")) {
                await this.loadDecisions();
            }
            await this.refreshOrganizationOverviewSilently();
        } catch (error) {
            this.showAlert("审批失败：" + error.message, "error");
        }
    }

    fillOrganizationReviewNote(_action, text) {
        this.orgReviewNote = String(text || "");
        const noteInput = document.querySelector("[data-org-review-note]");
        if (noteInput instanceof HTMLTextAreaElement) {
            noteInput.value = this.orgReviewNote;
            noteInput.focus();
            noteInput.setSelectionRange(noteInput.value.length, noteInput.value.length);
        }
    }

    async refreshOrganizationOverviewSilently() {
        if (!this.companyMode) return;
        try {
            const data = await this.api("/organization");
            if (!this.companyMode) return;
            this.orgOverview = data;
            if (this.orgApprovalCaseId) {
                const queueItem = (data.approval_queue || [])
                    .find((item) => item.case_id === this.orgApprovalCaseId);
                this.orgApprovalCaseCanReview = Boolean(queueItem?.can_review);
            }
            this.updateOrganizationTopbar();
            this.renderOrganizationWorkspace();
        } catch {
            // Keep the current overview when a background refresh fails.
        }
    }

    renderCompanyWorkflowResult(message, run) {
        if (!message) return;
        const levelNames = {
            decision: "决策层",
            executive: "高层领导",
            middle: "中层领导",
            worker: "基层员工",
        };
        const statusNames = {
            pending: "等待",
            ready: "可执行",
            running: "进行中",
            succeeded: "已完成",
            failed: "失败",
            blocked: "阻断",
            cancelled: "已取消",
        };
        const tasks = Array.isArray(run.tasks) ? run.tasks : [];
        const departments = Array.isArray(run.hierarchy) ? run.hierarchy : [];
        const groups = ["decision", "executive", "middle", "worker"]
            .map((level) => {
                const rows = tasks.filter((task) => task.level === level);
                if (!rows.length) return "";
                const items = rows.map((task) => `
                    <div class="team-claim-row">
                        <span class="status-pill ${task.status === "succeeded" ? "ok" : task.status === "failed" ? "bad" : "info"}">${this.esc(statusNames[task.status] || task.status)}</span>
                        <strong>${this.esc(task.stage || task.kind)} · ${this.esc(task.agent_name || task.agent_id)}</strong>
                        <small>${this.esc(task.department_name || task.department_code || "公司")} · 第 ${task.position + 1} 节点</small>
                    </div>`).join("");
                return `<section class="team-claim"><h4>${this.esc(levelNames[level])}</h4><div class="team-claim-list">${items}</div></section>`;
            })
            .join("");
        const departmentText = departments.length
            ? departments.map((item) => item.name || item.department_name || item.code).join("、")
            : "决策层正在确定责任部门";
        const output = run.output?.recommendation
            ? `<section class="team-manager-summary"><h4>高层最终简报</h4><p>${this.esc(run.output.recommendation)}</p></section>`
            : "";
        const card = document.createElement("section");
        card.className = "team-result-card company-workflow-card";
        card.innerHTML = `
            <div class="team-result-head">
                <strong>公司四层项目工作流</strong>
                <span class="status-pill ${run.status === "succeeded" ? "ok" : run.status === "failed" ? "bad" : "info"}">${this.esc(statusNames[run.status] || run.status)}</span>
                <span class="status-pill info">${Math.round(Number(run.progress || 0) * 100)}%</span>
            </div>
            <p class="team-result-footnote">责任部门：${this.esc(departmentText)}</p>
            <p class="team-result-footnote">决策层定责 → 高层设计 → 中层派发 → 基层执行 → 中层验收 → 高层汇报；验收不通过时自动创建基层返工和复验节点。</p>
            ${groups}
            ${output}
        `;
        const content = message.querySelector(".message-content");
        if (content) {
            content.textContent = "";
            content.appendChild(card);
        }
    }

    renderTeamResult(message, result) {
        if (!message) return;
        const card = document.createElement("section");
        card.className = "team-result-card";
        const head = document.createElement("div");
        head.className = "team-result-head";
        const title = document.createElement("strong");
        title.textContent = result.mode === "directory"
            ? "数字员工目录"
            : result.mode === "clarification" ? "岗位路由需要补充信息" : "经理汇总与岗位意见";
        const count = document.createElement("span");
        count.className = "status-pill info";
        count.textContent = `${Number(result.employee_count || result.employees?.length || 0)} 位在岗`;
        const routeConfidence = Number(result.routing?.confidence);
        head.append(title, count);
        if (Number.isFinite(routeConfidence) && result.mode !== "directory") {
            const confidence = document.createElement("span");
            confidence.className = "status-pill info";
            confidence.textContent = `路由 ${Math.round(routeConfidence * 100)}%`;
            head.appendChild(confidence);
        }
        card.appendChild(head);

        const claims = Array.isArray(result.claims) ? result.claims : [];
        const collaborationChain = Array.isArray(result.collaboration_chain)
            ? result.collaboration_chain
            : [];
        if (collaborationChain.length > 1) {
            const trace = document.createElement("div");
            trace.className = "team-collaboration-chain";
            trace.textContent = `员工协作链：${collaborationChain
                .map((step) => step.to_agent_name || "数字员工")
                .join(" → ")}`;
            card.appendChild(trace);
        }
        const manager = result.manager;
        if (manager && typeof manager === "object") {
            const managerCard = document.createElement("section");
            managerCard.className = "team-manager-summary";
            const managerHead = document.createElement("div");
            managerHead.className = "team-manager-head";
            const managerTitle = document.createElement("strong");
            managerTitle.textContent = "经理汇总";
            const managerStatus = document.createElement("span");
            const completionStatus = manager.completion_status || "needs_more_work";
            managerStatus.className = `status-pill ${completionStatus === "ready_for_human_review" ? "warn" : "bad"}`;
            managerStatus.textContent = completionStatus === "ready_for_human_review"
                ? "待人工评审"
                : completionStatus === "blocked" ? "已阻断" : "需补工作";
            managerHead.append(managerTitle, managerStatus);
            managerCard.appendChild(managerHead);

            const decision = document.createElement("p");
            decision.className = "team-manager-decision";
            decision.textContent = manager.decision || "暂不形成结论";
            const reason = document.createElement("p");
            reason.className = "team-manager-reason";
            reason.textContent = manager.reason || "尚未形成可用汇总。";
            managerCard.append(decision, reason);

            const conflicts = Array.isArray(manager.unresolved_conflicts)
                ? manager.unresolved_conflicts
                : [];
            if (conflicts.length) {
                const conflict = document.createElement("p");
                conflict.className = "team-manager-conflict";
                conflict.textContent = `待人工裁决 ${conflicts.length} 项：${conflicts
                    .slice(0, 2)
                    .map((item) => item.marker || item.text || "结论冲突")
                    .join("、")}`;
                managerCard.appendChild(conflict);
            }
            const approvals = Array.isArray(manager.required_approvals)
                ? manager.required_approvals
                : [];
            if (approvals.length) {
                const approval = document.createElement("small");
                approval.textContent = `人工审批：${approvals.join("；")}`;
                managerCard.appendChild(approval);
            }
            card.appendChild(managerCard);
        }
        if (claims.length) {
            claims.forEach((claim) => {
                const details = document.createElement("details");
                details.className = "team-claim";
                if (claim.status === "succeeded") details.open = true;
                const summary = document.createElement("summary");
                const identity = document.createElement("span");
                identity.className = "team-claim-identity";
                identity.innerHTML = `<strong>${this.esc(claim.agent_name || "数字员工")}</strong><span>${this.esc(claim.role_code || "general")} · ${this.esc(claim.kb_name || "本岗位知识库")}</span>`;
                const state = document.createElement("span");
                const statusClass = claim.status === "succeeded" ? "ok" : claim.status === "blocked" ? "warn" : "bad";
                const statusLabel = claim.status === "succeeded" ? "已认领并完成" : claim.status === "blocked" ? "已阻断" : "执行失败";
                state.className = `status-pill ${statusClass}`;
                state.textContent = statusLabel;
                summary.append(identity, state);
                details.appendChild(summary);

                const reason = document.createElement("p");
                reason.className = "team-claim-reason";
                reason.textContent = claim.claim_reason || claim.task || "按岗位范围认领";
                details.appendChild(reason);
                if (claim.answer) {
                    const answer = document.createElement("div");
                    answer.className = "team-claim-answer";
                    this.setRichText(answer, claim.answer);
                    details.appendChild(answer);
                }
                if (claim.error) {
                    const error = document.createElement("p");
                    error.className = "team-claim-error";
                    error.textContent = claim.error;
                    details.appendChild(error);
                }
                const meta = document.createElement("small");
                meta.textContent = `证据 ${Number(claim.evidence?.length || 0)} 条 · 运行 ${claim.run_id || "未创建"}`;
                details.appendChild(meta);
                card.appendChild(details);
            });
        } else if (result.mode === "directory" && Array.isArray(result.employees) && result.employees.length) {
            const list = document.createElement("div");
            list.className = "team-employee-grid";
            result.employees.forEach((employee) => {
                const row = document.createElement("article");
                row.className = "team-employee-row";
                row.innerHTML = `
                    <div><strong>${this.esc(employee.name)}</strong><span class="status-pill ok">${this.esc(employee.status === "active" ? "在岗" : (employee.status || "未知"))}</span></div>
                    <p>${this.esc(employee.role_code || "general")} · ${this.esc(employee.department || "未设部门")} · ${this.esc(employee.kb_name || "知识库")}</p>
                    <small>可认领：${this.esc((employee.claim_topics || []).join("、") || "通用资料检索")}</small>`;
                list.appendChild(row);
            });
            card.appendChild(list);
        }

        const footnote = document.createElement("p");
        footnote.className = "team-result-footnote";
        footnote.textContent = result.mode === "clarification"
            ? "系统未启动员工或创建运行记录；补充一个关键信息后会重新路由。"
            : "团队问答只形成岗位建议并保留证据；不会自动执行外部写操作，最终责任仍由人工负责人承担。";
        card.appendChild(footnote);
        message.appendChild(card);
    }

    async persistTeamTurn(query, result, sources) {
        if (!this.currentSession?.id) return;
        try {
            await this.api(`/sessions/${this.currentSession.id}/messages`, {
                method: "POST",
                body: { role: "user", content: query },
            });
            await this.api(`/sessions/${this.currentSession.id}/messages`, {
                method: "POST",
                body: {
                    role: "assistant",
                    content: result.answer || "",
                    sources,
                    verification: this.currentVerification,
                    timings: {},
                },
            });
        } catch (error) {
            console.error("团队消息保存失败", error);
        }
    }

    async handleEvent(payload) {
        const { event, data } = payload;
        const requestId = payload.request_id || null;
        const requestMatches = !requestId
            || requestId === this.activeRequestId
            || requestId === this.completedRequestId;
        if (!requestMatches) return;
        if (event === "hits") {
            this.currentSources = data || [];
        } else if (event === "token") {
            this.hideTypingIndicator();
            this.appendToken(String(data ?? ""));
        } else if (event === "replace") {
            this.hideTypingIndicator();
            let message = this.el.messages.querySelector(".message.assistant.streaming");
            if (!message) {
                message = this.appendMessage("assistant", "");
                message.classList.add("streaming");
            }
            const body = message.querySelector(".message-content");
            body.textContent = String(data ?? "");
            this.currentSources = [];
            this.currentVerification = payload.verification || this.currentVerification;
            this.scrollBottom();
        } else if (event === "done") {
            this.hideTypingIndicator();
            this.completedRequestId = requestId || this.activeRequestId;
            if (Array.isArray(data)) this.currentSources = data;
            else if (Array.isArray(data?.sources)) this.currentSources = data.sources;
            if (payload.verification) this.currentVerification = payload.verification;
            this.isStreaming = false;
            this.activeRequestId = null;
            this.finalizeAssistant(this.completedRequestId);
            this.showSources(this.currentSources);
            await this.persistAgentTurn();
            this.setInputBusy(false);
            this.loadSessions();
            this.loadKnowledgeBases();
        } else if (event === "error") {
            this.hideTypingIndicator();
            this.isStreaming = false;
            this.activeRequestId = null;
            this.finalizeAssistant();
            this.setInputBusy(false);
            await this.persistAgentTurn();
            this.showAlert(`回答失败：${data}`, "error");
        } else if (event === "cancelled") {
            this.finishStoppedStream();
        } else if (event === "metadata") {
            if (Array.isArray(data?.sources)) this.currentSources = data.sources;
            if (data?.verification) this.currentVerification = data.verification;
            if (data?.timings && typeof data.timings === "object") {
                this.currentTimings = { ...data.timings };
            }
            this.refreshCurrentEvidence();
        } else if (event === "action" && data?.tool) {
            const indicator = document.querySelector("#typing-indicator .typing-indicator");
            if (indicator) indicator.setAttribute("aria-label", `正在使用 ${data.tool}`);
        }
    }

    setInputBusy(busy) {
        this.el["chat-input"].disabled = busy;
        this.el["send-btn"].hidden = busy;
        this.el["stop-btn"].hidden = !busy;
        this.el["send-btn"].disabled = false;
        if (!busy) this.el["chat-input"].focus();
    }

    stopStreaming() {
        if (!this.isStreaming) return;
        if (this.teamAbortController) {
            this.teamAbortController.abort();
            this.teamAbortController = null;
            this.hideTypingIndicator();
            this.isStreaming = false;
            this.activeRequestId = null;
            this.appendMessage("assistant", "已停止本次团队查询。本次未执行任何业务动作。");
            this.setInputBusy(false);
            return;
        }
        const requestId = this.activeRequestId;
        const socket = this.activeSocket || (this.agentMode ? this.agentWs : this.ws);
        if (requestId && socket?.readyState === WebSocket.OPEN) {
            socket.send(JSON.stringify({ event: "cancel", request_id: requestId }));
        }
        this.activeRequestId = null;
        this.activeSocket = null;
        this.finishStoppedStream();
    }

    finishStoppedStream() {
        if (!this.isStreaming && this.activeRequestId == null) return;
        this.hideTypingIndicator();
        this.isStreaming = false;
        this.activeRequestId = null;
        this.finalizeAssistant();
        if (this.currentSources.length) this.showSources(this.currentSources);
        this.setInputBusy(false);
        this.persistAgentTurn().catch(() => {});
    }

    async persistAgentTurn() {
        const pending = this.pendingAgentPersist;
        this.pendingAgentPersist = null;
        if (!pending || !this.currentSession?.id) return;
        try {
            await this.api(`/sessions/${this.currentSession.id}/messages`, {
                method: "POST",
                body: { role: "user", content: pending.query },
            });
            const assistant = Array.from(this.el.messages.querySelectorAll(".message.assistant .message-content")).pop();
            const answer = assistant?.textContent?.trim() || "";
            if (answer) {
                await this.api(`/sessions/${this.currentSession.id}/messages`, {
                    method: "POST",
                body: {
                    role: "assistant",
                    content: answer,
                    sources: this.currentSources,
                    verification: this.currentVerification,
                    timings: this.currentTimings,
                },
                });
            }
        } catch (error) {
            console.error("Agent 消息保存失败", error);
        }
    }

    resizeComposer() {
        const input = this.el["chat-input"];
        if (!input) return;
        input.style.height = "auto";
        input.style.height = `${Math.min(input.scrollHeight, 180)}px`;
    }

    clearMessages() {
        this.el.messages.innerHTML = this.welcomeMarkup();
        this.bindWelcomeActions();
        this.currentSources = [];
        this.currentVerification = null;
        this.currentTimings = {};
        this.completedRequestId = null;
        this.lastAssistantMessage = null;
    }

    appendMessage(role, content, timestamp) {
        this.el.messages.querySelector(".empty-state")?.remove();
        const wrap = document.createElement("div");
        wrap.className = `message ${role}`;
        const body = document.createElement("div");
        body.className = "message-content";
        if (role === "assistant") this.setRichText(body, content);
        else body.textContent = content;
        wrap.appendChild(body);
        const time = document.createElement("div");
        time.className = "message-time";
        time.textContent = this.formatTime(timestamp) || this.formatTime(new Date().toISOString());
        wrap.appendChild(time);
        this.el.messages.appendChild(wrap);
        this.scrollBottom();
        return wrap;
    }

    appendToken(token) {
        let message = this.el.messages.querySelector(".message.assistant.streaming");
        if (!message) {
            message = document.createElement("div");
            message.className = "message assistant streaming";
            const body = document.createElement("div");
            body.className = "message-content";
            message.appendChild(body);
            const time = document.createElement("div");
            time.className = "message-time";
            time.textContent = this.formatTime(new Date().toISOString());
            message.appendChild(time);
            this.el.messages.appendChild(message);
        }
        message.querySelector(".message-content").textContent += token;
        this.scrollBottom();
    }

    finalizeAssistant(requestId = null) {
        const streaming = Array.from(this.el.messages.querySelectorAll(".message.assistant.streaming"));
        streaming.forEach((message) => {
            message.classList.remove("streaming");
            const body = message.querySelector(".message-content");
            this.setRichText(body, body.textContent);
            this.addMessageActions(message, this.lastUserQuery, this.currentSources);
            this.lastAssistantMessage = message;
            this.attachEvidence(
                message,
                this.currentVerification,
                this.currentTimings,
                this.currentSources,
                this.lastUserQuery,
            );
        });
        if (streaming.length && requestId) this.completedRequestId = requestId;
    }

    showTypingIndicator() {
        this.hideTypingIndicator();
        const message = document.createElement("div");
        message.className = "message assistant";
        message.id = "typing-indicator";
        message.innerHTML = '<div class="typing-indicator" aria-label="正在回答"><span></span><span></span><span></span></div>';
        this.el.messages.appendChild(message);
        this.scrollBottom();
    }

    hideTypingIndicator() {
        document.getElementById("typing-indicator")?.remove();
    }

    showSources(sources) {
        if (!sources?.length) return;
        const box = document.createElement("details");
        box.className = "message sources";
        const summary = document.createElement("summary");
        summary.textContent = `来源 ${sources.length}`;
        box.appendChild(summary);
        const list = document.createElement("ul");
        sources.forEach((source, index) => {
            const item = document.createElement("li");
            const button = document.createElement("button");
            button.type = "button";
            button.className = "source-link";
            const score = typeof source.score === "number" ? this.scoreLabel(source) : "";
            button.innerHTML = `<strong>${this.esc(source.index || index + 1)}</strong><span>${this.esc(source.title || source.source || "资料")}${source.metadata?.kb_name ? ` · ${this.esc(source.metadata.kb_name)}` : ""}</span><span class="score">${this.esc(score)}</span>`;
            button.addEventListener("click", () => this.showChunkDetail(source));
            item.appendChild(button);
            list.appendChild(item);
        });
        box.appendChild(list);
        this.el.messages.appendChild(box);
        this.scrollBottom();
    }

    scoreLabel(source) {
        const label = source.score_kind === "keyword" ? "词面" : source.score_kind === "rerank" ? "相关" : "相近";
        return `${label} ${source.score.toFixed(2)}`;
    }

    durationLabel(value) {
        const ms = Number(value);
        if (!Number.isFinite(ms) || ms < 0) return "—";
        return ms >= 1000 ? `${(ms / 1000).toFixed(ms >= 10000 ? 0 : 1)} 秒` : `${Math.round(ms)} ms`;
    }

    evidenceStatus(verification) {
        const status = verification?.refused ? "refused" : (verification?.status || "unverified");
        return {
            status,
            label: {
                verified: "依据充分",
                partial: "部分待核实",
                unverified: "未通过校验",
                refused: "无依据拒答",
            }[status] || "待校验",
            note: {
                verified: "关键事实均能找到对应原文。",
                partial: "结论有来源，但仍有事实或引用需要人工核对。",
                unverified: "引用覆盖或原文接地不足，请打开来源逐项核对。",
                refused: "当前知识库没有足够依据，系统已拒答并记录知识缺口。",
            }[status] || "系统尚未返回完整的可验证性报告。",
        };
    }

    attachEvidence(message, verification, timings, sources = [], query = "") {
        if (!message) return;
        message.querySelector(".evidence-card")?.remove();
        if (!verification && !sources?.length && !Object.keys(timings || {}).length) return;
        const state = this.evidenceStatus(verification);
        const ratio = Number(verification?.cited_sentence_ratio);
        const sourceList = Array.isArray(sources) ? sources : [];
        const issues = [];
        if (verification?.invalid_citations?.length) {
            issues.push(`无效引用：${verification.invalid_citations.map((item) => `[${item}]`).join("、")}`);
        }
        if (verification?.unsupported_facts?.length) {
            issues.push(`待核实事实：${verification.unsupported_facts.slice(0, 4).join("、")}`);
        }
        if (verification?.unsupported_sentences?.length) {
            issues.push(`${verification.unsupported_sentences.length} 句引用与所引原文贴合度不足`);
        }
        const card = document.createElement("section");
        card.className = "evidence-card";
        card.dataset.status = state.status;
        card.innerHTML = `
            <div class="evidence-head">
                <span class="evidence-badge">${this.esc(state.label)}</span>
                <span class="evidence-time">${this.esc(this.durationLabel(timings?.total_ms))}</span>
            </div>
            <div class="evidence-metrics">
                <span class="evidence-metric"><strong>${Number.isFinite(ratio) ? `${Math.round(ratio * 100)}%` : "—"}</strong> 句子引用率</span>
                <span class="evidence-metric"><strong>${sourceList.length}</strong> 个来源</span>
                <span class="evidence-metric"><strong>${this.esc(this.durationLabel(timings?.retrieval_ms))}</strong> 检索</span>
                <span class="evidence-metric"><strong>${this.esc(this.durationLabel(timings?.ttft_ms))}</strong> 首字</span>
            </div>
            <p class="evidence-note">${this.esc(state.note)}</p>
            ${issues.length ? `<p class="evidence-note evidence-warning">${this.esc(issues.join("；"))}</p>` : ""}
            ${this.conflictMarkup(verification?.conflicts || [])}
            ${sourceList.length ? `<div class="evidence-source-row">${sourceList.slice(0, 5).map((source, index) =>
                `<button class="evidence-source" type="button" data-evidence-source="${index}" title="${this.esc(source.title || source.source || "查看引用原文")}">[${this.esc(source.index || index + 1)}] ${this.esc(source.title || source.source || "来源")}</button>`
            ).join("")}</div>` : ""}
            ${state.status === "refused" ? '<div class="evidence-head"><span class="evidence-note">已进入知识缺口队列</span><button class="evidence-action" type="button" data-evidence-upload>补充资料</button></div>' : ""}`;
        card.querySelectorAll("[data-evidence-source]").forEach((button) => {
            button.addEventListener("click", () => {
                const source = sourceList[Number(button.dataset.evidenceSource)];
                if (source) this.showChunkDetail(source);
            });
        });
        card.querySelector("[data-evidence-upload]")?.addEventListener("click", () => {
            if (!this.currentKb) this.showAlert("请先选择要补充资料的知识库", "error");
            else this.el["file-input"].click();
        });
        const actions = message.querySelector(":scope > .message-actions");
        if (actions) message.insertBefore(card, actions);
        else message.appendChild(card);
    }

    refreshCurrentEvidence() {
        if (!this.lastAssistantMessage || !document.body.contains(this.lastAssistantMessage)) return;
        this.attachEvidence(
            this.lastAssistantMessage,
            this.currentVerification,
            this.currentTimings,
            this.currentSources,
            this.lastUserQuery,
        );
        this.scrollBottom();
    }

    async showChunkDetail(source) {
        const panel = this.el["citation-panel"];
        if (!panel) return;
        const sequence = ++this.citationSequence;
        const metadata = source.metadata || {};
        const sourcePath = source.source || source.filepath || metadata.source || metadata.filepath || "";
        const title = source.title || metadata.title || sourcePath || "引用";
        this.el["citation-title"].textContent = title;
        this.el["citation-source"].textContent = [metadata.kb_name || source.kb_name, sourcePath].filter(Boolean).join(" · ");
        this.el["citation-source"].title = sourcePath;
        this.el["citation-content"].innerHTML = `<div class="citation-loading">${this.esc(source.snippet || source.text || "")}</div>`;
        panel.hidden = false;

        if (!sourcePath) {
            this.renderCitationFallback(source);
            return;
        }
        const params = new URLSearchParams({ limit: "200" });
        const citationKbId = source.kb_id || metadata.kb_id || this.currentKb?.id;
        if (citationKbId) params.set("kb_id", citationKbId);
        try {
            const data = await this.api(`/documents/${encodeURIComponent(sourcePath)}/chunks?${params}`);
            if (sequence !== this.citationSequence) return;
            this.renderCitationChunks(data.chunks || [], source);
        } catch (error) {
            if (sequence !== this.citationSequence) return;
            this.renderCitationFallback(source, error.message);
        }
    }

    renderCitationChunks(chunks, source) {
        const box = this.el["citation-content"];
        if (!chunks.length) {
            this.renderCitationFallback(source);
            return;
        }
        const metadata = source.metadata || {};
        const citedId = source.chunk_id || metadata.chunk_id || source.id || "";
        const citedIndex = source.chunk_index ?? metadata.chunk_index;
        const citedText = source.snippet || source.text || source.content || "";
        const sorted = chunks.slice().sort((a, b) => Number(a.metadata?.chunk_index || 0) - Number(b.metadata?.chunk_index || 0));
        let selected = citedId ? sorted.findIndex((chunk) => chunk.id === citedId) : -1;
        if (selected < 0 && citedIndex != null) {
            selected = sorted.findIndex((chunk) => Number(chunk.metadata?.chunk_index) === Number(citedIndex));
        }
        if (selected < 0 && citedText) {
            selected = sorted.findIndex((chunk) => chunk.text === citedText || String(chunk.text || "").startsWith(citedText));
        }
        const activeChunk = selected >= 0 ? sorted[selected] : null;
        const activeMeta = activeChunk?.metadata || metadata;
        const page = Number(source.page ?? activeMeta.page);
        const bbox = source.page_bbox || this.parsePageBbox(activeMeta.page_bbox);
        const sourcePath = source.source || activeMeta.source || "";
        const isPdf = String(sourcePath).toLowerCase().endsWith(".pdf");
        const contentType = source.content_type || activeMeta.content_type || "text";
        let locator = "";
        if (isPdf && Number.isFinite(page)) {
            const params = new URLSearchParams();
            const citationKbId = source.kb_id || activeMeta.kb_id || this.currentKb?.id;
            if (citationKbId) params.set("kb_id", citationKbId);
            const href = `/api/v1/documents/${encodeURIComponent(sourcePath)}/file?${params}#page=${page}&zoom=page-width`;
            const previewParams = new URLSearchParams({ page: String(page) });
            if (citationKbId) previewParams.set("kb_id", citationKbId);
            if (Array.isArray(bbox) && bbox.length === 4) previewParams.set("bbox", JSON.stringify(bbox));
            const previewHref = `/api/v1/documents/${encodeURIComponent(sourcePath)}/page-image?${previewParams}`;
            const bboxLabel = Array.isArray(bbox) && bbox.length === 4
                ? `版面区域 ${bbox.map((value) => Number(value).toFixed(0)).join(", ")}`
                : "版面坐标不可用";
            locator = `<div class="citation-locator">
                <span><strong>第 ${page} 页</strong> · ${this.esc(bboxLabel)}</span>
                <a href="${this.esc(href)}" target="_blank" rel="noopener">打开 PDF 原文</a>
            </div>
            <figure class="citation-page-preview"><img src="${this.esc(previewHref)}" loading="lazy" alt="引用原文第 ${page} 页，红色框标出引用区域"></figure>`;
        } else if (contentType === "table" || activeMeta.has_tables) {
            const tableId = source.table_id || activeMeta.table_id;
            const rows = source.row_start && source.row_end ? `第 ${source.row_start}-${source.row_end} 行` : "";
            locator = `<div class="citation-locator"><span>${this.esc([activeMeta.sheet ? `工作表 ${activeMeta.sheet}` : "", source.cell_range || activeMeta.cell_range || rows].filter(Boolean).join(" · "))}</span>${tableId ? `<button class="evidence-action" type="button" data-open-table="${this.esc(tableId)}">打开表格查询</button>` : ""}</div>`;
        } else if (contentType === "image") {
            const previewParams = new URLSearchParams();
            const citationKbId = source.kb_id || activeMeta.kb_id || this.currentKb?.id;
            if (citationKbId) previewParams.set("kb_id", citationKbId);
            const imageHref = `/api/v1/documents/${encodeURIComponent(sourcePath)}/file?${previewParams}`;
            locator = `<div class="citation-locator"><span>${this.esc(source.vision_caption || activeMeta.vision_caption || "图片区域")}</span><a href="${this.esc(imageHref)}" target="_blank" rel="noopener">打开图片</a></div>`;
        }
        box.innerHTML = locator + sorted.map((chunk, index) => {
            const section = chunk.metadata?.chunk_prefix || chunk.metadata?.breadcrumb || (index === selected ? "引用原文" : "");
            return `<article class="citation-chunk ${index === selected ? "active" : ""}" data-citation-chunk="${this.esc(chunk.id)}"
                    ${index === selected ? 'aria-current="true"' : ""}>
                <div class="citation-chunk-head">
                    <span>${this.esc(section || `第 ${index + 1} 段`)}</span>
                    <span>${index + 1}/${sorted.length}</span>
                </div>
                <div class="citation-chunk-text">${this.esc(chunk.text || "")}</div>
            </article>`;
        }).join("");
        const active = box.querySelector(".citation-chunk.active");
        box.querySelector("[data-open-table]")?.addEventListener("click", (event) => {
            this.openTableQuery(source, event.currentTarget.dataset.openTable);
        });
        requestAnimationFrame(() => active?.scrollIntoView({ block: "center" }));
    }

    renderCitationFallback(source, error = "") {
        const text = source.snippet || source.content || source.text || "";
        const sourcePath = source.source || source.filepath || "";
        const page = Number(source.page);
        const contentType = source.content_type || source.metadata?.content_type || "text";
        let locator = "";
        if (String(sourcePath).toLowerCase().endsWith(".pdf") && Number.isFinite(page)) {
            const params = new URLSearchParams();
            const citationKbId = source.kb_id || this.currentKb?.id;
            if (citationKbId) params.set("kb_id", citationKbId);
            const href = `/api/v1/documents/${encodeURIComponent(sourcePath)}/file?${params}#page=${page}&zoom=page-width`;
            const previewParams = new URLSearchParams({ page: String(page) });
            if (citationKbId) previewParams.set("kb_id", citationKbId);
            const previewHref = `/api/v1/documents/${encodeURIComponent(sourcePath)}/page-image?${previewParams}`;
            locator = `<div class="citation-locator"><span>第 ${page} 页</span><a href="${this.esc(href)}" target="_blank" rel="noopener">打开 PDF 原文</a></div>
                <figure class="citation-page-preview"><img src="${this.esc(previewHref)}" loading="lazy" alt="引用原文第 ${page} 页"></figure>`;
        }
        if (contentType === "table" && (source.table_id || source.metadata?.table_id)) {
            locator += `<div class="citation-locator"><span>${this.esc(source.cell_range || source.metadata?.cell_range || "结构化表格")}</span><button class="evidence-action" type="button" data-open-table="${this.esc(source.table_id || source.metadata?.table_id)}">打开表格查询</button></div>`;
        }
        this.el["citation-content"].innerHTML = locator + (text
            ? `<article class="citation-chunk active"><div class="citation-chunk-text">${this.esc(text)}</div></article>`
            : `<div class="citation-empty">${this.esc(error || "原文不可用")}</div>`);
        this.el["citation-content"].querySelector("[data-open-table]")?.addEventListener("click", (event) => {
            this.openTableQuery(source, event.currentTarget.dataset.openTable);
        });
    }

    parsePageBbox(value) {
        if (Array.isArray(value) && value.length === 4) return value;
        if (!value) return null;
        try {
            const parsed = JSON.parse(value);
            return Array.isArray(parsed) && parsed.length === 4 ? parsed : null;
        } catch (_error) {
            return null;
        }
    }

    closeCitation() {
        const panel = this.el["citation-panel"];
        if (!panel) return;
        this.citationSequence += 1;
        panel.hidden = true;
    }

    addUserActions(message, query) {
        if (!message || message.querySelector(".message-actions")) return;
        const actions = document.createElement("div");
        actions.className = "message-actions";
        const edit = this.actionButton("edit", "编辑并重发");
        edit.addEventListener("click", () => this.editQuery(query));
        const regenerate = this.actionButton("refresh", "重新生成");
        regenerate.addEventListener("click", () => this.regenerate(query));
        actions.append(edit, regenerate);
        message.appendChild(actions);
    }

    editQuery(query) {
        if (this.isStreaming) this.stopStreaming();
        const input = this.el["chat-input"];
        input.value = query;
        this.resizeComposer();
        input.focus();
        input.setSelectionRange(input.value.length, input.value.length);
    }

    async regenerate(query) {
        if (this.isStreaming) this.stopStreaming();
        const input = this.el["chat-input"];
        input.value = query;
        this.resizeComposer();
        await this.sendMessage();
    }

    addMessageActions(message, query, sources = []) {
        if (!message || message.querySelector(".message-actions")) return;
        const actions = document.createElement("div");
        actions.className = "message-actions";
        const answer = message.querySelector(".message-content")?.textContent || "";

        const copy = this.actionButton("copy", "复制");
        copy.addEventListener("click", async () => {
            try {
                await navigator.clipboard.writeText(answer);
                copy.setAttribute("aria-label", "已复制");
                setTimeout(() => copy.setAttribute("aria-label", "复制"), 1200);
            } catch {
                this.showAlert("复制失败", "error");
            }
        });

        const helpful = this.actionButton("up", "有帮助");
        const notHelpful = this.actionButton("down", "没帮助");
        helpful.addEventListener("click", () => this.submitFeedback(helpful, notHelpful, "helpful", query, answer, sources));
        notHelpful.addEventListener("click", () => this.openFeedback(query, answer, sources));

        const regenerate = this.actionButton("refresh", "重新生成");
        regenerate.addEventListener("click", () => this.regenerate(query));

        actions.append(copy, helpful, notHelpful, regenerate);
        message.appendChild(actions);
    }

    actionButton(icon, label) {
        const button = document.createElement("button");
        button.type = "button";
        button.setAttribute("aria-label", label);
        button.title = label;
        button.innerHTML = this.icon(icon);
        return button;
    }

    async submitFeedback(selected, other, rating, query, answer, sources) {
        if (!query) return;
        try {
            await this.api("/feedback", {
                method: "POST",
                body: {
                    query,
                    answer,
                    sources_json: JSON.stringify(sources || []),
                    rating,
                    correction: "",
                    question_type: "",
                    citation_issue: false,
                    missing_source: false,
                    kb_id: this.currentKb?.id || null,
                    session_id: this.currentSession?.id || null,
                },
            });
            selected.setAttribute("aria-pressed", "true");
            other.setAttribute("aria-pressed", "false");
            this.showAlert("已记录");
        } catch (error) {
            this.showAlert(`反馈失败：${error.message}`, "error");
        }
    }

    openFeedback(query, answer, sources) {
        if (!query) return;
        this.feedbackContext = {
            query,
            answer: answer || "",
            sources: Array.isArray(sources) ? sources : [],
            kb_id: this.currentKb?.id || null,
            session_id: this.currentSession?.id || null,
        };
        this.el["feedback-form"].reset();
        this.el["feedback-result"].textContent = "";
        this.openModalElement(this.el["feedback-modal"]);
    }

    async submitNotHelpfulFeedback() {
        const context = this.feedbackContext;
        if (!context) {
            this.el["feedback-result"].textContent = "反馈上下文已失效，请重新点击没帮助";
            return;
        }
        const button = this.el["feedback-submit"];
        button.disabled = true;
        this.el["feedback-result"].textContent = "正在进入治理队列";
        try {
            const result = await this.api("/feedback", {
                method: "POST",
                body: {
                    query: context.query,
                    answer: context.answer,
                    sources_json: JSON.stringify(context.sources),
                    rating: "not_helpful",
                    correction: this.el["feedback-correction"].value.trim(),
                    question_type: this.el["feedback-type"].value,
                    citation_issue: this.el["feedback-citation"].checked || this.el["feedback-type"].value === "citation",
                    missing_source: this.el["feedback-missing"].checked || this.el["feedback-type"].value === "missing_source",
                    kb_id: context.kb_id,
                    session_id: context.session_id,
                },
            });
            this.el["feedback-result"].textContent = result.knowledge_gap_id
                ? `已进入知识缺口队列 · ${result.knowledge_gap_id.slice(0, 8)}`
                : "反馈已提交";
            this.showAlert(result.knowledge_gap_id ? "差评已进入质量治理队列" : "已记录反馈");
            setTimeout(() => this.closeAllModals(), 900);
        } catch (error) {
            this.el["feedback-result"].textContent = `提交失败：${error.message}`;
        } finally {
            button.disabled = false;
        }
    }

    scrollBottom() {
        this.el.messages.scrollTop = this.el.messages.scrollHeight;
    }

    openSearch() {
        this.openModalElement(this.el["search-modal"]);
        this.el["search-input"].value = "";
        this.el["search-results"].innerHTML = "";
        this.el["search-all-kbs"].checked = this.searchAllKbs;
        this.updateSearchScope();
        requestAnimationFrame(() => this.el["search-input"].focus());
    }

    updateSearchScope() {
        this.searchAllKbs = Boolean(this.el["search-all-kbs"]?.checked);
        if (this.el["search-scope-label"]) {
            this.el["search-scope-label"].textContent = this.searchAllKbs
                ? `当前：全部 ${this.knowledgeBases.length} 个可访问知识库`
                : `当前：${this.currentKb?.name || "默认知识库"}`;
        }
    }

    scheduleSearch() {
        clearTimeout(this.searchTimer);
        const query = this.el["search-input"].value.trim();
        if (query.length < 2) {
            this.searchHits = [];
            this.el["search-results"].innerHTML = "";
            return;
        }
        this.searchTimer = setTimeout(() => this.runSearch(query), 180);
    }

    async runSearch(query) {
        const sequence = ++this.searchSequence;
        this.el["search-results"].innerHTML = '<div class="command-empty">搜索中</div>';
        try {
            const data = await this.api("/search", {
                method: "POST",
                body: {
                    query,
                    top_k: Math.min(this.topK, 8),
                    kb_id: this.searchAllKbs ? null : (this.currentKb?.id || null),
                    all_kbs: this.searchAllKbs,
                },
            });
            if (sequence !== this.searchSequence) return;
            this.searchHits = data.hits || [];
            this.searchConflicts = data.conflicts || [];
            this.renderSearchResults();
        } catch (error) {
            if (sequence !== this.searchSequence) return;
            this.el["search-results"].innerHTML = `<div class="command-empty">${this.esc(error.message)}</div>`;
        }
    }

    renderSearchResults() {
        const box = this.el["search-results"];
        if (!this.searchHits.length) {
            box.innerHTML = `${this.conflictMarkup(this.searchConflicts)}<div class="command-empty">无结果</div>`;
            return;
        }
        box.innerHTML = `${this.conflictMarkup(this.searchConflicts)}${this.searchHits.map((hit, index) => `
            <button class="command-result" type="button" data-hit="${index}">
                <span class="command-result-head">
                    <span>${this.esc(hit.metadata?.title || hit.metadata?.source || "资料")}</span>
                    <span>${this.esc([hit.kb_name || hit.metadata?.kb_name, hit.metadata?.breadcrumb || hit.metadata?.source || ""].filter(Boolean).join(" · "))}</span>
                </span>
                <p>${this.esc(hit.text || "")}</p>
            </button>
        `).join("")}`;
        box.querySelectorAll("[data-hit]").forEach((button) => {
            button.addEventListener("click", () => {
                const hit = this.searchHits[Number(button.dataset.hit)];
                this.closeAllModals();
                if (hit) this.showChunkDetail({ ...hit, title: hit.metadata?.title || hit.metadata?.source });
            });
        });
    }

    conflictMarkup(conflicts = []) {
        if (!Array.isArray(conflicts) || !conflicts.length) return "";
        return `<section class="conflict-card" aria-label="知识冲突提醒">
            <h4>检测到 ${conflicts.length} 处知识冲突，请确认适用版本</h4>
            <div class="conflict-values">${conflicts.slice(0, 4).map((conflict) => `
                <div class="conflict-value">
                    <strong>${conflict.values.map((value) => this.esc(value.value)).join(" / ")}</strong>
                    <small>${this.esc(conflict.values.flatMap((value) => value.sources || []).slice(0, 5).map((source) => `${source.source || "资料"}${source.page ? ` 第 ${source.page} 页` : ""}`).join("；"))}</small>
                </div>`).join("")}</div>
        </section>`;
    }

    openImport() {
        if (!this.currentKb) {
            this.showAlert("请先选择知识库", "error");
            return;
        }
        this.openModalElement(this.el["import-modal"]);
        this.webSearchResults = [];
        this.el["web-search-results"].innerHTML = "";
        this.el["web-search-toolbar"].hidden = true;
        this.el["web-search-input"].value = "";
        this.setWebSearchStatus("", false);
        this.el["import-url-input"].value = "";
        requestAnimationFrame(() => this.el["web-search-input"].focus());
    }

    setWebSearchStatus(message, isError = false) {
        const status = this.el["web-search-status"];
        if (!status) return;
        status.textContent = message || "";
        status.classList.toggle("active", Boolean(message));
        status.classList.toggle("error", Boolean(isError));
    }

    async searchWebResources() {
        if (!this.currentKb) {
            this.showAlert("请先选择知识库", "error");
            return;
        }
        const query = this.el["web-search-input"].value.trim();
        if (!query) return;
        const button = this.el["web-search-submit"];
        const oldLabel = button.textContent;
        button.disabled = true;
        button.textContent = "搜索中";
        this.setWebSearchStatus("正在聚合公开网页搜索结果，首次启动浏览器可能较慢…");
        try {
            const data = await this.api("/web/search", {
                method: "POST",
                body: {
                    query,
                    engine: this.el["web-search-engine"].value || "auto",
                    limit: 10,
                    kb_id: this.currentKb.id,
                },
            });
            this.webSearchResults = data.results || [];
            this.renderWebSearchResults(data);
        } catch (error) {
            this.webSearchResults = [];
            this.el["web-search-results"].innerHTML = "";
            this.el["web-search-toolbar"].hidden = true;
            this.setWebSearchStatus(`搜索失败：${error.message}`, true);
        } finally {
            button.disabled = false;
            button.textContent = oldLabel;
        }
    }

    renderWebSearchResults(data) {
        const box = this.el["web-search-results"];
        const results = this.webSearchResults;
        const failed = data.meta?.engines_failed || [];
        const took = Number(data.meta?.took_ms || 0);
        const elapsed = took ? ` · ${(took / 1000).toFixed(1)} 秒` : "";
        const failedText = failed.length ? ` · ${failed.length} 个引擎暂不可用` : "";
        this.setWebSearchStatus(`找到 ${results.length} 条候选结果${elapsed}${failedText}`);
        this.el["web-search-toolbar"].hidden = false;
        if (!results.length) {
            box.innerHTML = '<div class="web-result-empty">没有找到可导入的网页，请换关键词或指定搜索引擎。</div>';
            this.updateWebSelection();
            return;
        }
        box.innerHTML = results.map((item, index) => `
            <label class="web-result">
                <input type="checkbox" data-web-result="${index}" aria-label="选择 ${this.esc(item.title)}">
                <span class="web-result-main">
                    <span class="web-result-head">
                        <span class="web-result-title">${this.esc(item.title || item.url)}</span>
                        <span class="web-result-badge">${this.esc(item.engine || "web")} · #${Number(item.rank || index + 1)}</span>
                    </span>
                    <span class="web-result-url">${this.esc(item.display_url || item.domain || item.url)}</span>
                    <span class="web-result-snippet">${this.esc(item.snippet || "打开来源页查看完整内容")}</span>
                    ${item.already_imported ? '<span class="web-result-imported">当前知识库已有，可重新导入更新</span>' : ""}
                </span>
            </label>
        `).join("");
        this.updateWebSelection();
    }

    selectAllWebResults(checked) {
        this.el["web-search-results"].querySelectorAll("[data-web-result]").forEach((input) => {
            input.checked = checked;
        });
        this.updateWebSelection();
    }

    selectedWebResults() {
        return Array.from(this.el["web-search-results"].querySelectorAll("[data-web-result]:checked"))
            .map((input) => this.webSearchResults[Number(input.dataset.webResult)])
            .filter(Boolean);
    }

    updateWebSelection() {
        const selected = this.selectedWebResults();
        this.el["web-search-count"].textContent = `${this.webSearchResults.length} 个结果 · 已选 ${selected.length}`;
        this.el["web-import-selected"].disabled = !selected.length;
    }

    async importSelectedWebResults() {
        if (!this.currentKb) return;
        const selected = this.selectedWebResults();
        if (!selected.length) return;
        const button = this.el["web-import-selected"];
        const oldLabel = button.textContent;
        button.disabled = true;
        button.textContent = `提交中 0/${selected.length}`;
        this.setWebSearchStatus(`正在提交 ${selected.length} 个网页入库任务…`);
        try {
            const queued = await this.api("/ingest/urls", {
                method: "POST",
                body: {
                    urls: selected.map((item) => ({ url: item.url, title: item.title })),
                    kb_id: this.currentKb.id,
                    timeout: 30,
                },
            });
            const failures = [...(queued.failures || [])];
            let docs = 0;
            let ingested = 0;
            let changed = 0;
            let unchanged = 0;
            const jobs = queued.jobs || [];
            for (let index = 0; index < jobs.length; index += 1) {
                const job = jobs[index];
                button.textContent = `导入中 ${index + 1}/${jobs.length}`;
                try {
                    const result = await this.waitForIngestJob(job.job_id, job.title || job.url, index + 1, jobs.length);
                    docs += Number(result.docs || 0);
                    ingested += Number(result.ingested ?? result.chunks ?? 0);
                    changed += Number(result.changed || 0);
                    unchanged += Number(result.unchanged || 0);
                    const source = this.webSearchResults.find((item) => item.url === job.url);
                    if (source) source.already_imported = true;
                } catch (error) {
                    failures.push(`${job.title || job.url}：${error.message}`);
                }
            }
            this.renderWebSearchResults({
                meta: {},
            });
            if (failures.length) {
                this.setWebSearchStatus(`${docs} 篇完成，${failures.length} 个失败：${failures[0]}`, true);
                this.showAlert(`批量导入完成 ${docs} 篇，${failures.length} 个失败`, "error");
            } else {
                const summary = this.ingestResultText({ docs, ingested, changed, unchanged }) || "网页已导入知识库";
                this.setWebSearchStatus(summary);
                this.showAlert(summary);
                this.closeAllModals();
            }
            await this.loadKnowledgeBases();
        } catch (error) {
            this.setWebSearchStatus(`导入失败：${error.message}`, true);
        } finally {
            button.disabled = false;
            button.textContent = oldLabel;
            this.updateWebSelection();
            this.setIngestStatus("", 0, false);
        }
    }

    async importUrl(url, kbId = this.currentKb?.id) {
        if (!url || !kbId) return;
        const button = this.el["import-url-submit"];
        button.disabled = true;
        const oldLabel = button.textContent;
        button.textContent = "导入中";
        try {
            let result = await this.api("/ingest/url", {
                method: "POST",
                body: { url, kb_id: kbId, background: true, timeout: 30 },
            });
            if (result.job_id) {
                result = await this.waitForIngestJob(result.job_id, result.title || url);
            }
            this.closeAllModals();
            this.showAlert(`已导入 ${result.title || url}`);
            await this.loadKnowledgeBases();
        } catch (error) {
            this.showAlert(`导入失败：${error.message}`, "error");
        } finally {
            button.disabled = false;
            button.textContent = oldLabel;
        }
    }

    async openUploadOptions(files) {
        const selected = Array.from(files || []);
        if (!selected.length) return;
        if (!this.currentKb) {
            this.showAlert("请先选择知识库", "error");
            return;
        }
        this.pendingUploadFiles = selected;
        this.el["upload-file-summary"].textContent = selected.map((file) => file.name).join("、");
        this.el["upload-change-note"].value = "";
        this.el["upload-require-review"].checked = false;
        await this.loadAclTemplates();
        this.openModalElement(this.el["upload-options-modal"]);
        requestAnimationFrame(() => this.el["upload-change-note"].focus());
    }

    submitUploadOptions() {
        const files = this.pendingUploadFiles;
        if (!files.length) return;
        const options = {
            changeNote: this.el["upload-change-note"].value.trim(),
            requireReview: this.el["upload-require-review"].checked,
            aclTemplateId: this.el["upload-acl-template"].value,
        };
        this.closeAllModals();
        this.pendingUploadFiles = [];
        this.uploadFiles(files, options);
    }

    async uploadFiles(files, options = {}) {
        if (!files?.length) return;
        if (!this.currentKb) {
            this.showAlert("请先选择知识库", "error");
            return;
        }
        const controls = [this.el["upload-btn"], ...document.querySelectorAll("[data-upload]")];
        controls.forEach((button) => { button.disabled = true; });
        try {
            const queued = [];
            const failures = [];
            for (const file of Array.from(files)) {
                const form = new FormData();
                form.append("file", file);
                form.append("kb_id", this.currentKb.id);
                form.append("background", "true");
                form.append("version", "true");
                form.append("change_note", options.changeNote || "");
                form.append("require_review", String(Boolean(options.requireReview)));
                if (options.aclTemplateId) form.append("acl_template_id", options.aclTemplateId);
                try {
                    const job = await this.api("/ingest", { method: "POST", body: form, raw: true });
                    queued.push({ file, job });
                } catch (error) {
                    failures.push(`${file.name}：${error.message}`);
                }
            }

            let docs = 0;
            let ingested = 0;
            let changed = 0;
            let unchanged = 0;
            let pendingReview = 0;
            for (let index = 0; index < queued.length; index += 1) {
                const { file, job } = queued[index];
                try {
                    const result = await this.waitForIngestJob(job.job_id, file.name, index + 1, queued.length);
                    docs += Number(result.docs || 0);
                    ingested += Number(result.ingested ?? result.chunks ?? 0);
                    changed += Number(result.changed || 0);
                    unchanged += Number(result.unchanged || 0);
                    if (result.status === "pending_review") pendingReview += 1;
                } catch (error) {
                    failures.push(`${file.name}：${error.message}`);
                }
            }
            if (pendingReview) {
                this.showAlert(`${pendingReview} 个文件已保存为待审核版本，请在“文档版本”中查看差异并发布`);
                this.refreshGovernanceBadge();
            } else if (failures.length) {
                const summary = this.ingestResultText({ docs, ingested, changed, unchanged });
                const prefix = summary ? `${summary}；` : "";
                this.showAlert(`${prefix}${failures.length} 个文件失败：${failures[0]}`, "error");
            } else if (docs || ingested || changed || unchanged) {
                const summary = this.ingestResultText({ docs, ingested, changed, unchanged });
                this.showAlert(summary);
            }
            await this.loadKnowledgeBases();
            if (this.el["docs-modal"].classList.contains("active")) await this.loadDocs();
        } catch (error) {
            this.showAlert(`添加失败：${error.message}`, "error");
        } finally {
            controls.forEach((button) => { button.disabled = false; });
            this.setIngestStatus("", 0, false);
        }
    }

    async waitForIngestJob(jobId, label, index = 1, total = 1) {
        if (!jobId) throw new Error("缺少入库任务");
        const stageLabels = { queued: "排队", started: "处理", parse: "解析", chunk: "分块", upsert: "写入", invalidate: "收尾", done: "完成" };
        while (true) {
            const job = await this.api(`/ingest/jobs/${encodeURIComponent(jobId)}`);
            const progress = Math.round(Number(job.progress || 0) * 100);
            const stage = stageLabels[job.stage] || job.stage || "处理";
            this.setIngestStatus(`${label} · ${stage}${total > 1 ? ` ${index}/${total}` : ""}`, progress, true);
            if (job.status === "done") {
                this.setIngestStatus(`${label} · 完成`, 100, true);
                return job.result || {};
            }
            if (["failed", "interrupted"].includes(job.status)) {
                throw new Error(job.error || "任务已中断");
            }
            await new Promise((resolve) => setTimeout(resolve, 700));
        }
    }

    setIngestStatus(text, progress, visible) {
        if (!this.el["ingest-status"]) return;
        this.el["ingest-status"].hidden = !visible;
        this.el["ingest-status-text"].textContent = text;
        this.el["ingest-progress"].value = progress;
    }

    ingestResultText(result) {
        const hasIncremental = result.changed != null || result.unchanged != null;
        const changed = Number(result.changed || 0);
        const unchanged = Number(result.unchanged || 0);
        const written = Number(result.ingested ?? result.chunks ?? 0);
        if (hasIncremental && !changed && unchanged) {
            return "资料未变化";
        }
        if (hasIncremental && changed) {
            const skipped = unchanged ? ` · ${unchanged} 个未变化` : "";
            return `已入库 ${changed} 个来源 · ${written} 个分块${skipped}`;
        }
        const docs = Number(result.docs || 0);
        return docs || written ? `${docs} 篇 · ${written} 个分块` : "";
    }

    toggleModeMenu() {
        const open = this.el["mode-menu"].hidden;
        this.el["mode-menu"].hidden = !open;
        this.el["mode-btn"].setAttribute("aria-expanded", String(open));
        if (open) this.el["mode-menu"].querySelector("button")?.focus();
    }

    closeModeMenu() {
        if (!this.el["mode-menu"] || this.el["mode-menu"].hidden) return;
        this.el["mode-menu"].hidden = true;
        this.el["mode-btn"].setAttribute("aria-expanded", "false");
    }

    chooseConversationMode(mode) {
        this.modeInitialized = true;
        if (mode === "team") {
            this.setConversationMode("team");
            this.syncUrl();
            if (!this.agents.length) this.openAgents();
            return;
        }
        if (mode === "agent") {
            if (this.activeAgent && !this.agentMode) this.setConversationMode("agent");
            else this.openAgents();
            this.syncUrl();
            return;
        }
        this.setConversationMode(mode);
        this.syncUrl();
    }

    setConversationMode(mode, { loadOrganization = true } = {}) {
        this.directMode = mode === "direct";
        this.agentMode = mode === "agent" && !!this.activeAgent;
        this.companyMode = mode === "company";
        this.teamMode = mode === "team";
        this.el["mode-label"].textContent = this.agentMode
            ? this.activeAgent.name
            : this.companyMode ? "我的智能组织"
            : this.teamMode ? "数字员工团队"
            : (this.directMode ? "模型" : "知识库");
        this.el["chat-input"].placeholder = this.companyMode
            ? "输入甲方任务：目标、期限、预算、风险和验收要求"
            : this.teamMode
            ? "直接输入任务，例如：我现在有哪些员工；或让团队评估模型灰度方案"
            : "问制度、合同或产品资料";
        this.el["mode-menu"].querySelectorAll("[data-mode]").forEach((button) => {
            button.setAttribute("aria-checked", String(button.dataset.mode === mode));
        });
        this.el["mode-btn"].title = this.agentMode
            ? `${this.activeAgent.name} · ${this.currentKb?.name || ""}`
            : this.companyMode ? "我的智能组织、数字员工、公司任务与待审批"
            : this.teamMode ? "问题将由匹配的数字员工自动认领" : "";
        this.el["organization-btn"]?.classList.toggle("is-active", this.companyMode);
        const workspace = this.el["organization-workspace"];
        if (this.companyMode) {
            this.el.messages.hidden = true;
            if (workspace) workspace.hidden = false;
            if (!this.el["citation-panel"]?.hidden) this.closeCitation();
            this.updateOrganizationTopbar();
            if (loadOrganization) this.ensureOrganizationWorkspace();
        } else {
            this.stopOrganizationPolling();
            if (workspace) workspace.hidden = true;
            this.el.messages.hidden = false;
            if (this.currentKb) {
                this.renderCurrentKb();
            } else {
                this.el["current-kb-name"].textContent = "知识库";
                this.el["kb-meta"].textContent = "";
            }
        }
    }

    async loadAgents() {
        const [agentResult, templateResult] = await Promise.allSettled([
            this.api("/agents"),
            this.api("/agent/templates"),
        ]);
        if (agentResult.status === "fulfilled") {
            this.agents = agentResult.value.agents || [];
        } else {
            this.agents = [];
        }
        this.agentTemplates = templateResult.status === "fulfilled" ? (templateResult.value.templates || []) : [];
        if (this.activeAgent) {
            this.activeAgent = this.agents.find((agent) => agent.id === this.activeAgent.id) || null;
        }
        const activeEmployees = this.agents.filter((agent) => agent.status === "active");
        const requestedCompany = this.urlState().mode === "company";
        if (!this.modeInitialized && !requestedCompany && activeEmployees.length) {
            this.modeInitialized = true;
            this.setConversationMode("team");
        } else if (this.teamMode && !activeEmployees.length) {
            this.setConversationMode("knowledge");
        }
        if (!this.activeAgent && this.agentMode) this.setConversationMode("knowledge");
    }

    async openAgents() {
        this.showAgentsList();
        if (!this.orgOverview) await this.loadOrganizationOverview({ render: false });
        await this.loadAgents();
        this.renderAgents();
        this.openModalElement(this.el["agents-modal"]);
    }

    showAgentsList() {
        this.el["agents-list-view"].hidden = false;
        this.el["agent-form"].hidden = true;
        this.renderAgents();
    }

    renderAgents() {
        const box = this.el["agents-list"];
        if (!box) return;
        const templates = this.agentTemplates.length ? `
            <section class="agent-templates">
                <div class="agent-template-grid">${this.agentTemplates.map((template) => `
                    <button class="agent-template" type="button" data-agent-template="${this.esc(template.id)}">
                        <strong>${this.esc(template.name)}</strong>
                        <small>${this.esc(template.description || "预填工作说明与工具")}</small>
                        <span class="status-pill info">使用模板</span>
                    </button>`).join("")}</div>
            </section>` : "";
        const rows = this.agents.length ? this.agents.map((agent) => {
            const kbName = this.knowledgeBases.find((kb) => kb.id === agent.kb_id)?.name || "知识库";
            const status = String(agent.status || "active");
            const active = status === "active";
            const roleName = this.organizationRoleName(agent.role_code) || "通用岗位";
            const departmentName = this.organizationDepartmentName(agent.department) || "未设部门";
            const displayName = this.organizationEmployeeName(agent);
            const toggleLabel = active ? "暂停接单" : (status === "retired" ? "重新启用" : "恢复接单");
            return `<div class="agent-row ${this.activeAgent?.id === agent.id ? "active" : ""} agent-row-${this.esc(status)}" data-agent-row="${this.esc(agent.id)}">
                <button class="agent-select" type="button" data-agent-use="${this.esc(agent.id)}">
                    <span class="agent-name">${this.esc(displayName)} <span class="status-pill ${active ? "ok" : status === "paused" ? "warn" : "bad"}">${this.esc(this.organizationStatusLabel(status))}</span></span>
                    <span class="agent-meta">${this.esc(roleName)} · ${this.esc(departmentName)} · ${this.esc(kbName)} · ${agent.allowed_tools.length} 项工具</span>
                </button>
                <div class="agent-row-actions">
                    <button class="btn btn-ghost btn-sm" type="button" data-agent-toggle="${this.esc(agent.id)}" data-agent-next-status="${active ? "paused" : "active"}">${toggleLabel}</button>
                    <button class="icon-button agent-edit" type="button" data-agent-edit="${this.esc(agent.id)}" aria-label="编辑 ${this.esc(agent.name)}">
                        <svg viewBox="0 0 20 20" aria-hidden="true"><path d="m12.5 4 3.5 3.5-8 8H4.5V12z"/><path d="m11 5.5 3.5 3.5"/></svg>
                    </button>
                </div>
            </div>`;
        }).join("") : '<div class="command-empty">还没有数字员工；可以从上方模板开始创建。</div>';
        box.innerHTML = `${templates}${rows}`;
        box.querySelectorAll("[data-agent-template]").forEach((button) => {
            button.addEventListener("click", () => {
                const template = this.agentTemplates.find((item) => item.id === button.dataset.agentTemplate);
                if (template) this.startAgentEditor(null, template);
            });
        });
        box.querySelectorAll("[data-agent-use]").forEach((button) => {
            button.addEventListener("click", () => {
                const agent = this.agents.find((item) => item.id === button.dataset.agentUse);
                if (!agent) return;
                if (agent.status === "active") this.activateAgent(agent);
                else this.startAgentEditor(agent);
            });
        });
        box.querySelectorAll("[data-agent-toggle]").forEach((button) => {
            button.addEventListener("click", () => {
                this.toggleAgentStatus(button.dataset.agentToggle, button.dataset.agentNextStatus);
            });
        });
        box.querySelectorAll("[data-agent-edit]").forEach((button) => {
            button.addEventListener("click", () => {
                const agent = this.agents.find((item) => item.id === button.dataset.agentEdit);
                if (agent) this.startAgentEditor(agent);
            });
        });
    }

    async toggleAgentStatus(agentId, nextStatus) {
        if (!agentId || !["active", "paused"].includes(nextStatus)) return;
        const current = this.agents.find((agent) => agent.id === agentId);
        const wasRetired = current?.status === "retired";
        try {
            const updated = await this.api("/agents/" + encodeURIComponent(agentId), {
                method: "PATCH",
                body: { status: nextStatus },
            });
            this.agents = this.agents.map((agent) => agent.id === agentId ? updated : agent);
            if (this.activeAgent?.id === agentId) this.activeAgent = updated;
            this.renderAgents();
            this.showAlert(
                nextStatus === "active"
                    ? (wasRetired ? "数字员工已重新启用" : "数字员工已恢复接单")
                    : "数字员工已暂停接单，正在办理的记录不受影响",
                "success",
            );
            if (this.companyMode) await this.refreshOrganizationOverviewSilently();
        } catch (error) {
            this.showAlert("状态调整失败：" + error.message, "error");
        }
    }

    async activateAgent(agent) {
        this.activeAgent = agent;
        this.modeInitialized = true;
        const kb = this.knowledgeBases.find((item) => item.id === agent.kb_id);
        if (kb) this.currentKb = kb;
        this.currentSession = null;
        this.renderKnowledgeBases();
        this.renderCurrentKb();
        this.clearMessages();
        this.syncUrl();
        await this.loadSessions();
        this.setConversationMode("agent");
        this.closeAllModals();
        this.setSidebarOpen(false);
        this.el["chat-input"].focus();
    }

    async startAgentEditor(agent = null, template = null) {
        const source = agent || template || {};
        this.el["agents-list-view"].hidden = true;
        this.el["agent-form"].hidden = false;
        this.el["agent-id"].value = agent?.id || "";
        this.el["agent-name"].value = source.name || "";
        this.el["agent-kb"].innerHTML = this.knowledgeBases.map((kb) =>
            `<option value="${this.esc(kb.id)}">${this.esc(kb.name)}</option>`
        ).join("");
        this.el["agent-kb"].value = source.kb_id || this.currentKb?.id || this.knowledgeBases[0]?.id || "";
        this.el["agent-instructions"].value = source.instructions || "";
        this.el["agent-role-code"].value = source.role_code || "";
        this.el["agent-department"].value = source.department || this.currentUser?.department || "";
        this.el["agent-status"].value = source.status || "active";
        this.el["agent-scope"].value = JSON.stringify(source.scope || {}, null, 2);
        this.el["agent-sla"].value = JSON.stringify(source.sla || {
            hours_by_risk: { low: 72, medium: 24, high: 8, critical: 2 },
        }, null, 2);
        this.el["agent-budget"].value = JSON.stringify(source.cost_budget || {}, null, 2);
        this.el["agent-shift"].value = JSON.stringify(source.shift || {}, null, 2);
        this.el["agent-escalation"].value = JSON.stringify(source.escalation || [], null, 2);
        this.el["agent-delete"].hidden = !agent;
        this.el["agent-form-result"].textContent = template && !agent ? "模板已填入；保存后会创建一位新的数字员工。" : "";
        this.agentMaxSteps = source.max_steps || 5;
        const defaults = ["search_documents", "list_documents", "get_document_chunks", "calculator", "get_current_time", "text_stats"];
        this.agentSelectedTools = new Set(source.allowed_tools || defaults);
        this.agentToolsRendered = false;
        await this.loadAgentToolOptions();
        requestAnimationFrame(() => this.el["agent-name"].focus());
    }

    async loadAgentToolOptions() {
        const selected = this.el["agent-tools"].querySelectorAll("input:checked");
        if (this.agentToolsRendered) {
            this.agentSelectedTools = new Set(Array.from(selected).map((input) => input.value));
        }
        const selectedTools = this.agentSelectedTools || new Set();
        const kbId = this.el["agent-kb"].value;
        this.el["agent-tools"].innerHTML = '<span class="muted small">加载中</span>';
        let builtinTools = [];
        try {
            const params = new URLSearchParams();
            if (kbId) params.set("kb_id", kbId);
            const data = await this.api(`/agent/tools?${params}`);
            builtinTools = data.tools || [];
        } catch (error) {
            this.el["agent-form-result"].textContent = error.message;
        }
        const mcpTools = await this.loadMcpToolCatalog();
        const tools = [...builtinTools, ...mcpTools];
        const known = new Set(tools.map((tool) => tool.name));
        selectedTools.forEach((name) => {
            if (!known.has(name)) tools.push({ name, description: "当前不可用" });
        });
        const labels = {
            search_documents: "搜索资料", list_documents: "资料列表",
            get_document_chunks: "查看原文", calculator: "计算",
            get_current_time: "时间", text_stats: "文本统计", python_eval: "代码",
        };
        this.el["agent-tools"].innerHTML = tools.map((tool) => `
            <label class="agent-tool" title="${this.esc(tool.description || "")}">
                <input type="checkbox" value="${this.esc(tool.name)}" ${selectedTools.has(tool.name) ? "checked" : ""}>
                <span>${this.esc(labels[tool.name] || tool.name)}</span>
            </label>`).join("");
        this.agentSelectedTools = selectedTools;
        this.agentToolsRendered = true;
    }

    async saveAgent() {
        const id = this.el["agent-id"].value;
        const name = this.el["agent-name"].value.trim();
        const kbId = this.el["agent-kb"].value;
        if (!name || !kbId) return;
        const allowedTools = Array.from(this.el["agent-tools"].querySelectorAll("input:checked")).map((input) => input.value);
        let scope;
        let sla;
        let costBudget;
        let shift;
        let escalation;
        try {
            scope = JSON.parse(this.el["agent-scope"].value || "{}");
            sla = JSON.parse(this.el["agent-sla"].value || "{}");
            costBudget = JSON.parse(this.el["agent-budget"].value || "{}");
            shift = JSON.parse(this.el["agent-shift"].value || "{}");
            escalation = JSON.parse(this.el["agent-escalation"].value || "[]");
        } catch (error) {
            this.el["agent-form-result"].textContent = `高级规则格式有误，请检查括号、引号和逗号：${error.message}`;
            return;
        }
        const payload = {
            name,
            kb_id: kbId,
            instructions: this.el["agent-instructions"].value.trim(),
            allowed_tools: allowedTools,
            max_steps: this.agentMaxSteps || 5,
            role_code: this.el["agent-role-code"].value.trim(),
            department: this.el["agent-department"].value.trim(),
            status: this.el["agent-status"].value,
            scope,
            sla,
            cost_budget: costBudget,
            shift,
            escalation,
        };
        const button = this.el["agent-save"];
        button.disabled = true;
        this.el["agent-form-result"].textContent = "保存中";
        try {
            const saved = await this.api(id ? `/agents/${id}` : "/agents", {
                method: id ? "PATCH" : "POST",
                body: payload,
            });
            await this.loadAgents();
            if (this.agentEditorFromOrganization) {
                this.agentEditorFromOrganization = false;
                this.closeAllModals();
                await this.loadOrganizationOverview({ render: false });
                this.modeInitialized = true;
                this.setConversationMode("company");
                this.renderOrganizationWorkspace();
                this.showAlert("数字员工设置已保存", "success");
            } else {
                await this.activateAgent(saved);
            }
        } catch (error) {
            this.el["agent-form-result"].textContent = error.message;
        } finally {
            button.disabled = false;
        }
    }

    async deleteAgent() {
        const id = this.el["agent-id"].value;
        if (!id || !confirm("确定删除这位数字员工吗？删除后无法恢复，已有办理记录会继续保留。")) return;
        try {
            await this.api(`/agents/${id}`, { method: "DELETE" });
            if (this.activeAgent?.id === id) {
                this.activeAgent = null;
                this.setConversationMode("knowledge");
            }
            await this.loadAgents();
            this.showAgentsList();
        } catch (error) {
            this.el["agent-form-result"].textContent = error.message;
        }
    }

    async openMcpServers() {
        this.el["mcp-form-result"].textContent = "";
        this.openModalElement(this.el["mcp-modal"]);
        await this.loadMcpServers();
    }

    async loadMcpServers() {
        const box = this.el["mcp-servers-list"];
        try {
            const data = await this.api("/mcp/servers");
            this.mcpServers = data.servers || [];
        } catch (error) {
            box.innerHTML = `<div class="command-empty">${this.esc(error.message)}</div>`;
            return;
        }
        if (!this.mcpServers.length) {
            box.innerHTML = '<div class="command-empty">暂无连接</div>';
            return;
        }
        const approvalLabels = { pending: "等待管理员审批", approved: "已批准", rejected: "已拒绝" };
        const approvalClasses = { pending: "warn", approved: "ok", rejected: "bad" };
        box.innerHTML = this.mcpServers.map((server) => {
            const approval = server.approval_status || "pending";
            const canTest = server.enabled && approval === "approved";
            return `
            <div class="mcp-row" data-mcp-row="${this.esc(server.id)}">
                <div class="mcp-main">
                    <span class="mcp-name">${this.esc(server.name)} <span class="status-pill ${approvalClasses[approval] || ""}">${this.esc(approvalLabels[approval] || approval)}</span></span>
                    <span class="mcp-meta">${server.enabled ? `${server.tool_count || 0} 工具` : "已停用"}${server.last_error ? ` · ${this.esc(server.last_error)}` : ""}</span>
                    <code class="mcp-command">${this.esc(server.command)}</code>
                </div>
                <button class="btn btn-ghost btn-sm" type="button" data-mcp-test="${this.esc(server.id)}" ${canTest ? "" : 'disabled title="管理员批准后才能检查"'}>检查</button>
                <button class="icon-button" type="button" data-mcp-delete="${this.esc(server.id)}" aria-label="删除 ${this.esc(server.name)}">
                    <svg viewBox="0 0 20 20" aria-hidden="true"><path d="M4 6h12M8 6V4h4v2M6 6l1 10h6l1-10"/></svg>
                </button>
            </div>`;
        }).join("");
        box.querySelectorAll("[data-mcp-test]").forEach((button) => {
            button.addEventListener("click", () => this.testMcpServer(button.dataset.mcpTest, button));
        });
        box.querySelectorAll("[data-mcp-delete]").forEach((button) => {
            button.addEventListener("click", () => this.deleteMcpServer(button.dataset.mcpDelete));
        });
    }

    async createMcpServer() {
        const argsText = this.el["mcp-args"].value.trim();
        let args = [];
        if (argsText) {
            try {
                const parsed = JSON.parse(argsText);
                if (!Array.isArray(parsed)) throw new Error("参数需要 JSON 数组");
                args = parsed.map(String);
            } catch {
                args = argsText.split(/\r?\n/).map((item) => item.trim()).filter(Boolean);
            }
        }
        const submit = this.el["mcp-form"].querySelector("button[type=submit]");
        submit.disabled = true;
        this.el["mcp-form-result"].textContent = "添加中";
        try {
            await this.api("/mcp/servers", {
                method: "POST",
                body: {
                    name: this.el["mcp-name"].value.trim(),
                    command: this.el["mcp-command"].value.trim(),
                    args,
                },
            });
            this.el["mcp-form"].reset();
            this.el["mcp-form-result"].textContent = "已添加";
            await this.loadMcpServers();
        } catch (error) {
            this.el["mcp-form-result"].textContent = error.message;
        } finally {
            submit.disabled = false;
        }
    }

    async testMcpServer(serverId, button) {
        button.disabled = true;
        button.textContent = "检查中";
        try {
            const result = await this.api(`/mcp/servers/${serverId}/test`, { method: "POST" });
            this.showAlert(`${result.tools.length} 个工具`);
            await this.loadMcpServers();
        } catch (error) {
            this.showAlert(error.message, "error");
            await this.loadMcpServers();
        }
    }

    async deleteMcpServer(serverId) {
        if (!confirm("删除这个连接？")) return;
        try {
            await this.api(`/mcp/servers/${serverId}`, { method: "DELETE" });
            await this.loadMcpServers();
        } catch (error) {
            this.showAlert(error.message, "error");
        }
    }

    async loadMcpToolCatalog() {
        const servers = this.mcpServers.length ? this.mcpServers : (await this.api("/mcp/servers").catch(() => ({ servers: [] }))).servers || [];
        const enabled = servers.filter((server) => server.enabled && (server.approval_status || "approved") === "approved");
        const results = await Promise.all(enabled.map(async (server) => {
            try {
                const data = await this.api(`/mcp/servers/${server.id}/tools`);
                return (data.tools || []).map((tool) => ({
                    ...tool,
                    description: `${server.name}：${tool.description || tool.remote_name}`,
                }));
            } catch {
                return [];
            }
        }));
        return results.flat();
    }

    async openDecisions() {
        this.openModalElement(this.el["decisions-modal"]);
        await this.loadDecisions();
    }

    async loadDecisions() {
        const content = this.el["decisions-content"];
        if (!content) return;
        content.innerHTML = '<div class="admin-empty">正在加载决策工作台</div>';
        try {
            const [list, summary, metrics, adapters, agents, runs] = await Promise.all([
                this.api("/decision-cases?limit=100"),
                this.api("/decision-cases/summary"),
                this.api("/decision-cases/metrics"),
                this.api("/decision-cases/execution/adapters").catch(() => ({ adapters: [] })),
                this.api("/agents").catch(() => ({ agents: [] })),
                this.api("/collaboration-runs?limit=10").catch(() => ({ items: [] })),
            ]);
            this.decisionData = {
                items: list.items || [], summary, metrics, adapters: adapters.adapters || [],
                agents: agents.agents || [], runs: runs.items || [],
            };
            this.renderDecisions();
        } catch (error) {
            content.innerHTML = `<div class="admin-empty">加载失败：${this.esc(error.message)}</div>`;
        }
    }

    renderDecisions() {
        const content = this.el["decisions-content"];
        const data = this.decisionData || {};
        const summary = data.summary || {};
        const metrics = data.metrics || {};
        const kbOptions = (this.knowledgeBases || []).map((kb) => `<option value="${this.esc(kb.id)}">${this.esc(kb.name)}</option>`).join("");
        const agentOptions = (data.agents || []).map((agent) => `<option value="${this.esc(agent.id)}">${this.esc(agent.name)} · ${this.esc(agent.role_code || "general")}</option>`).join("");
        const collaborationAgentOptions = (data.agents || []).map((agent) => `<label class="check-row"><input type="checkbox" name="decision-collaboration-agent" value="${this.esc(agent.id)}"> ${this.esc(agent.name)} · ${this.esc(agent.role_code || "general")}</label>`).join("");
        const adapterOptions = (data.adapters || []).map((name) => `<option value="${this.esc(name)}">${this.esc(name)}</option>`).join("");
        const cards = (data.items || []).map((item) => this.renderDecisionCase(item, adapterOptions)).join("");
        const managerOptions = (data.agents || []).map((agent) => `<option value="${this.esc(agent.id)}">${this.esc(agent.name)} · ${this.esc(agent.role_code || "manager")}</option>`).join("");
        const runCards = (data.runs || []).map((run) => {
            const done = (run.tasks || []).filter((task) => task.status === "succeeded").length;
            const tasks = (run.tasks || []).map((task) => `<span class="status-chip ${this.esc(task.status)}" title="${this.esc(task.task)}">${this.esc(task.agent_name || task.agent_id)} · ${this.esc(task.status)}</span>`).join(" ");
            const action = run.status === "paused" ? "resume" : (run.status === "failed" ? "retry" : "pause");
            const actionLabel = action === "resume" ? "继续" : (action === "retry" ? "重试" : "暂停");
            const controls = ["pending", "running", "paused", "failed"].includes(run.status)
                ? `<button class="btn btn-secondary btn-sm" type="button" data-collaboration-action="${action}" data-collaboration-run="${this.esc(run.id)}">${actionLabel}</button><button class="btn btn-ghost btn-sm" type="button" data-collaboration-action="cancel" data-collaboration-run="${this.esc(run.id)}">取消</button>`
                : "";
            return `<details class="admin-row"><summary><strong>${this.esc(run.title)}</strong><span class="status-chip ${this.esc(run.status)}">${this.esc(run.status)}</span><span>${done}/${(run.tasks || []).length} 节点</span><span>${Math.round(Number(run.progress || 0) * 100)}%</span></summary><div class="admin-row-meta">${this.esc(run.stage)}${run.case_id ? ` · 案例 ${this.esc(run.case_id)}` : ""}</div><div class="settings-action-row">${tasks}</div>${controls ? `<div class="settings-action-row">${controls}</div>` : ""}</details>`;
        }).join("");
        content.innerHTML = `
            <section class="admin-section">
                ${this.adminHeading("智能组织指标", "从建议采纳到业务结果的完整运营口径")}
                <div class="metric-grid">
                    ${this.adminMetric("案例", summary.total ?? 0)}
                    ${this.adminMetric("待复核", summary.pending_review ?? 0)}
                    ${this.adminMetric("SLA 超期", summary.overdue ?? 0)}
                    ${this.adminMetric("结果成功率", metrics.outcome_success_rate == null ? "—" : `${Math.round(metrics.outcome_success_rate * 100)}%`)}
                    ${this.adminMetric("人工改写率", metrics.human_rewrite_rate == null ? "—" : `${Math.round(metrics.human_rewrite_rate * 100)}%`)}
                    ${this.adminMetric("决策时延", metrics.median_decision_latency_minutes == null ? "—" : `${metrics.median_decision_latency_minutes} 分`)}
                </div>
            </section>
            <section class="admin-section">
                ${this.adminHeading("从业务事件创建", "自动检索知识库、生成证据和建议，并进入审批链")}
                <form id="decision-intake-form" class="stack-form">
                    <label class="form-label" for="decision-event-summary">业务事件</label>
                    <textarea id="decision-event-summary" class="form-control" rows="3" required></textarea>
                    <label class="form-label" for="decision-question">需要决策的问题</label>
                    <textarea id="decision-question" class="form-control" rows="2" required></textarea>
                    <div class="form-grid">
                        <label>决策类型<input id="decision-type" class="form-control" value="business_event"></label>
                        <label>金额<input id="decision-amount" class="form-control" type="number" min="0" step="0.01"></label>
                        <label>执行方式<select id="decision-action-mode" class="form-control"><option value="assisted">辅助人工</option><option value="manual">人工</option><option value="auto">自动执行</option><option value="blocked">阻断</option></select></label>
                        <label>知识库<select id="decision-kb" class="form-control"><option value="">不绑定</option>${kbOptions}</select></label>
                        <label>数字员工<select id="decision-agent" class="form-control"><option value="">不绑定</option>${agentOptions}</select></label>
                        <label>可见范围<select id="decision-visibility" class="form-control"><option value="knowledge_base">知识库成员</option><option value="private">私有</option><option value="department">部门</option><option value="organization">全组织</option></select></label>
                    </div>
                    <label class="check-row"><input id="decision-collaborate" type="checkbox"> 启用数字员工协作与冲突检查</label>
                    <fieldset id="decision-collaboration-agents-wrap" hidden>
                        <legend>选择协作数字员工（最多 3 个）</legend>
                        <div class="agent-tools">${collaborationAgentOptions}</div>
                    </fieldset>
                    <label class="check-row"><input id="decision-durable" type="checkbox"> 使用持久任务 DAG、断点恢复和经理 Agent 汇总</label>
                    <label id="decision-manager-wrap" hidden>经理 Agent<select id="decision-manager" class="form-control"><option value="">确定性汇总器</option>${managerOptions}</select></label>
                    <div id="decision-form-result" class="settings-result" aria-live="polite"></div>
                    <button class="btn btn-primary" type="submit">启动协作并创建案例</button>
                </form>
            </section>
            <section class="admin-section">
                ${this.adminHeading("持久协作任务", "岗位任务并行、经理依赖汇总、暂停恢复和跨请求进度")}
                <div class="decision-list">${runCards || '<div class="admin-empty">还没有持久协作任务</div>'}</div>
            </section>
            <section class="admin-section">
                ${this.adminHeading("案例队列", "审批、执行、结果和事件历史")}
                <div class="decision-list">${cards || '<div class="admin-empty">还没有决策案例</div>'}</div>
            </section>`;

        content.querySelector("#decision-intake-form")?.addEventListener("submit", (event) => {
            event.preventDefault();
            this.createDecisionFromEvent();
        });
        const collaborationToggle = content.querySelector("#decision-collaborate");
        const collaborationWrap = content.querySelector("#decision-collaboration-agents-wrap");
        const collaborationChecks = Array.from(content.querySelectorAll("input[name='decision-collaboration-agent']"));
        const durableToggle = content.querySelector("#decision-durable");
        const managerWrap = content.querySelector("#decision-manager-wrap");
        collaborationToggle?.addEventListener("change", () => {
            if (collaborationWrap) collaborationWrap.hidden = !collaborationToggle.checked;
            const primaryAgentId = content.querySelector("#decision-agent")?.value;
            const primaryCheck = collaborationChecks.find((input) => input.value === primaryAgentId);
            if (collaborationToggle.checked && primaryCheck) primaryCheck.checked = true;
        });
        content.querySelector("#decision-agent")?.addEventListener("change", () => {
            if (!collaborationToggle?.checked) return;
            const primaryAgentId = content.querySelector("#decision-agent")?.value;
            const primaryCheck = collaborationChecks.find((input) => input.value === primaryAgentId);
            if (!primaryCheck || primaryCheck.checked) return;
            const checked = collaborationChecks.filter((input) => input.checked);
            if (checked.length >= 3) {
                const removable = checked.find((input) => input.value !== primaryAgentId);
                if (removable) removable.checked = false;
            }
            primaryCheck.checked = true;
        });
        collaborationChecks.forEach((input) => input.addEventListener("change", () => {
            if (collaborationChecks.filter((item) => item.checked).length > 3) {
                input.checked = false;
                this.showAlert("最多选择 3 个协作数字员工", "error");
            }
        }));
        durableToggle?.addEventListener("change", () => {
            if (managerWrap) managerWrap.hidden = !durableToggle.checked;
            if (durableToggle.checked && collaborationToggle && !collaborationToggle.checked) {
                collaborationToggle.checked = true;
                collaborationToggle.dispatchEvent(new Event("change"));
            }
        });
        content.querySelectorAll("[data-collaboration-action]").forEach((button) => {
            button.addEventListener("click", () => this.controlCollaborationRun(
                button.dataset.collaborationRun,
                button.dataset.collaborationAction,
            ));
        });
        content.querySelectorAll("[data-decision-review]").forEach((button) => {
            button.addEventListener("click", () => this.reviewDecision(button.dataset.decisionReview, button.dataset.action));
        });
        content.querySelectorAll("[data-decision-execute]").forEach((button) => {
            button.addEventListener("click", () => this.executeDecision(button.dataset.decisionExecute));
        });
        content.querySelectorAll("form[data-decision-outcome]").forEach((form) => {
            form.addEventListener("submit", (event) => {
                event.preventDefault();
                this.recordDecisionOutcome(form.dataset.decisionOutcome, form);
            });
        });
    }

    renderDecisionCase(item, adapterOptions) {
        const evidence = (item.evidence || []).slice(0, 4).map((row) => `<li>${this.esc(row.source || row.citation || "来源")}：${this.esc((row.quote || row.snippet || "").slice(0, 260))}</li>`).join("");
        const canReview = ["pending_review", "changes_requested"].includes(item.status);
        const canExecute = item.status === "approved" && ["auto", "manual"].includes(item.action_mode);
        const canOutcome = ["approved", "executing", "failed"].includes(item.status);
        return `<details class="admin-row decision-case">
            <summary><strong>${this.esc(item.title)}</strong><span class="status-chip ${this.esc(item.status)}">${this.esc(item.status)}</span><span>${this.esc(item.risk_level)}</span><span>${this.esc(item.sla_due_at || "无 SLA")}</span></summary>
            <div class="admin-row-meta">${this.esc(item.question)}</div>
            <p><strong>建议：</strong>${this.esc(item.recommendation || "—")}</p>
            ${evidence ? `<ul>${evidence}</ul>` : '<p class="admin-row-meta">未检索到可引用证据</p>'}
            ${canReview ? `<div class="settings-action-row"><button class="btn btn-primary btn-sm" type="button" data-decision-review="${this.esc(item.id)}" data-action="approve">批准</button><button class="btn btn-secondary btn-sm" type="button" data-decision-review="${this.esc(item.id)}" data-action="request_changes">要求补充</button><button class="btn btn-ghost btn-sm" type="button" data-decision-review="${this.esc(item.id)}" data-action="reject">拒绝</button></div>` : ""}
            ${canExecute && adapterOptions ? `<div class="settings-action-row"><select id="decision-adapter-${this.esc(item.id)}" class="form-control">${adapterOptions}</select><button class="btn btn-primary btn-sm" type="button" data-decision-execute="${this.esc(item.id)}">执行业务动作</button></div>` : ""}
            ${canOutcome ? `<form class="stack-form" data-decision-outcome="${this.esc(item.id)}"><div class="form-grid"><label>结果<select name="status" class="form-control"><option value="succeeded">成功</option><option value="failed">失败</option><option value="inconclusive">无结论</option><option value="reverted">已回滚</option></select></label><label>返工次数<input class="form-control" name="rework" type="number" min="0" value="0"></label></div><label>结果说明<textarea class="form-control" name="summary" rows="2" required></textarea></label><button class="btn btn-secondary btn-sm" type="submit">记录结果并生成复盘</button></form>` : ""}
        </details>`;
    }

    async createDecisionFromEvent() {
        const result = this.el["decisions-content"]?.querySelector("#decision-form-result");
        const agentId = document.getElementById("decision-agent")?.value || null;
        const collaborateEnabled = Boolean(document.getElementById("decision-collaborate")?.checked);
        let collaborationAgentIds = collaborateEnabled
            ? Array.from(document.querySelectorAll("input[name='decision-collaboration-agent']:checked")).map((input) => input.value)
            : [];
        if (collaborateEnabled && agentId && !collaborationAgentIds.includes(agentId)) {
            collaborationAgentIds.unshift(agentId);
        }
        collaborationAgentIds = Array.from(new Set(collaborationAgentIds)).slice(0, 3);
        const collaborate = collaborateEnabled && collaborationAgentIds.length > 0;
        const durable = Boolean(document.getElementById("decision-durable")?.checked);
        const payload = {
            source_event_id: `web-${crypto.randomUUID?.() || Date.now()}`,
            title: document.getElementById("decision-event-summary")?.value.slice(0, 200),
            decision_type: document.getElementById("decision-type")?.value || "business_event",
            question: document.getElementById("decision-question")?.value || "",
            event_summary: document.getElementById("decision-event-summary")?.value || "",
            amount: Number(document.getElementById("decision-amount")?.value || 0) || null,
            action_mode: document.getElementById("decision-action-mode")?.value || "assisted",
            kb_id: document.getElementById("decision-kb")?.value || null,
            agent_id: agentId,
            visibility: document.getElementById("decision-visibility")?.value || "private",
            collaboration_agent_ids: collaborate ? collaborationAgentIds : [],
            source_channel: "decision_intake",
        };
        if (collaborateEnabled && !collaborationAgentIds.length) {
            if (result) result.textContent = "请至少选择 1 个协作数字员工";
            return;
        }
        if (!payload.question.trim()) {
            if (result) result.textContent = "决策问题不能为空";
            return;
        }
        if (durable) {
            if (!collaborationAgentIds.length) {
                if (result) result.textContent = "持久 DAG 至少需要 1 个协作数字员工";
                return;
            }
            if (result) result.textContent = "正在创建持久协作 DAG";
            try {
                let run = await this.api("/collaboration-runs", {
                    method: "POST",
                    body: {
                        title: payload.title,
                        question: payload.question,
                        event_summary: payload.event_summary,
                        decision_type: payload.decision_type,
                        risk_level: "medium",
                        action_mode: payload.action_mode,
                        employee_ids: collaborationAgentIds,
                        manager_agent_id: document.getElementById("decision-manager")?.value || null,
                        visibility: payload.visibility,
                        source_channel: "decision_collaboration",
                        source_event_id: payload.source_event_id,
                        auto_start: true,
                    },
                });
                for (let attempt = 0; attempt < 45 && ["pending", "running"].includes(run.status); attempt += 1) {
                    if (result) {
                        const done = (run.tasks || []).filter((task) => task.status === "succeeded").length;
                        result.textContent = `持久 DAG ${Math.round(Number(run.progress || 0) * 100)}% · ${done}/${(run.tasks || []).length} 节点完成`;
                    }
                    await new Promise((resolve) => setTimeout(resolve, 1200));
                    run = await this.api(`/collaboration-runs/${encodeURIComponent(run.id)}`);
                }
                await this.loadDecisions();
                if (run.status === "succeeded") {
                    this.showAlert("协作 DAG 已完成并生成待审批案例", "success");
                } else {
                    this.showAlert(`协作 DAG 状态：${run.status}`, run.status === "failed" ? "error" : "success");
                }
            } catch (error) {
                if (result) result.textContent = error.message;
            }
            return;
        }
        if (result) result.textContent = "正在检索知识并生成决策草案";
        try {
            await this.api("/decision-cases/intake", { method: "POST", body: payload });
            await this.loadDecisions();
            this.showAlert("决策案例已创建", "success");
        } catch (error) {
            if (result) result.textContent = error.message;
        }
    }

    async reviewDecision(caseId, action) {
        const note = window.prompt("审批意见（可留空）", "") || "";
        try {
            await this.api(`/decision-cases/${encodeURIComponent(caseId)}/review`, {
                method: "POST", body: { action, note },
            });
            await this.loadDecisions();
            this.showAlert("审批已记录", "success");
        } catch (error) {
            this.showAlert(error.message, "error");
        }
    }

    async controlCollaborationRun(runId, action) {
        try {
            await this.api(`/collaboration-runs/${encodeURIComponent(runId)}/${action}`, {
                method: "POST",
            });
            await this.loadDecisions();
            this.showAlert("协作任务状态已更新", "success");
        } catch (error) {
            this.showAlert(error.message, "error");
        }
    }

    async executeDecision(caseId) {
        const adapter = document.getElementById(`decision-adapter-${caseId}`)?.value || null;
        try {
            await this.api(`/decision-cases/${encodeURIComponent(caseId)}/execute`, {
                method: "POST", body: { adapter, async_execute: false },
            });
            await this.loadDecisions();
            this.showAlert("业务执行已记录", "success");
        } catch (error) {
            this.showAlert(error.message, "error");
        }
    }

    async recordDecisionOutcome(caseId, form) {
        try {
            await this.api(`/decision-cases/${encodeURIComponent(caseId)}/outcome`, {
                method: "POST",
                body: {
                    outcome_status: form.elements.status.value,
                    summary: form.elements.summary.value,
                    metrics: { rework_count: Number(form.elements.rework.value || 0) },
                },
            });
            await this.loadDecisions();
            this.showAlert("结果与组织学习样本已保存", "success");
        } catch (error) {
            this.showAlert(error.message, "error");
        }
    }

    async openAdmin() {
        const role = this.currentUser?.role || (this.authStatus?.team_mode ? "viewer" : "admin");
        if (role !== "admin") {
            this.showAlert("当前账号没有管理权限", "error");
            return;
        }
        this.openModalElement(this.el["admin-modal"]);
        await this.openAdminTab(this.adminTab || "overview");
    }

    async openAdminTab(tab) {
        const validTabs = new Set(["overview", "quality", "retrieval", "team", "audit", "eval", "backup"]);
        this.adminTab = validTabs.has(tab) ? tab : "overview";
        this.el["admin-tabs"]?.querySelectorAll("[data-admin-tab]").forEach((button) => {
            button.setAttribute("aria-selected", String(button.dataset.adminTab === this.adminTab));
        });
        const content = this.el["admin-content"];
        if (!content) return;
        content.innerHTML = '<div class="admin-empty">正在加载治理数据</div>';
        try {
            if (this.adminTab === "overview") {
                this.renderAdminOverview(await this.api("/admin/overview"));
            } else if (this.adminTab === "quality") {
                this.renderAdminQuality(await this.api("/admin/quality"));
            } else if (this.adminTab === "retrieval") {
                this.renderAdminRetrieval();
            } else if (this.adminTab === "team") {
                await this.loadAdminTeam();
            } else if (this.adminTab === "audit") {
                await this.loadAdminAudit();
            } else if (this.adminTab === "eval") {
                this.renderAdminEvaluation(await this.api("/admin/evaluations"));
            } else if (this.adminTab === "backup") {
                this.renderAdminBackup(await this.api("/admin/backup"));
            }
        } catch (error) {
            content.innerHTML = `<div class="admin-empty">加载失败：${this.esc(error.message)}</div>`;
        }
    }

    adminHeading(title, description, action = "") {
        return `<div class="admin-section-head"><div><h3>${this.esc(title)}</h3><p>${this.esc(description)}</p></div>${action}</div>`;
    }

    adminMetric(label, value) {
        return `<div class="metric-card"><span>${this.esc(label)}</span><strong>${this.esc(value)}</strong></div>`;
    }

    formatAdminTime(value) {
        if (!value) return "—";
        const date = new Date(value);
        return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString("zh-CN", { hour12: false });
    }

    formatTime(value) {
        if (!value) return "";
        const date = new Date(value);
        if (Number.isNaN(date.getTime())) return "";
        return new Intl.DateTimeFormat("zh-CN", {
            month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false,
        }).format(date);
    }

    sessionGroup(value) {
        if (!value) return "更早";
        const date = new Date(value);
        if (Number.isNaN(date.getTime())) return "更早";
        const startOfDay = (item) => new Date(
            item.getFullYear(), item.getMonth(), item.getDate()
        ).getTime();
        const diffDays = Math.floor((startOfDay(new Date()) - startOfDay(date)) / 86400000);
        if (diffDays <= 0) return "今天";
        if (diffDays === 1) return "昨天";
        if (diffDays < 7) return "7 天内";
        if (diffDays < 30) return "30 天内";
        return "更早";
    }

    sessionTime(value) {
        if (!value) return "";
        const date = new Date(value);
        if (Number.isNaN(date.getTime())) return "";
        const now = new Date();
        const sameDay = date.getFullYear() === now.getFullYear()
            && date.getMonth() === now.getMonth()
            && date.getDate() === now.getDate();
        if (sameDay) {
            return new Intl.DateTimeFormat("zh-CN", {
                hour: "2-digit", minute: "2-digit", hour12: false,
            }).format(date);
        }
        return new Intl.DateTimeFormat("zh-CN", {
            month: "numeric", day: "numeric",
        }).format(date);
    }

    renderAdminOverview(data) {
        const content = this.el["admin-content"];
        const ingest = data.ingest || {};
        const byStatus = ingest.by_status || {};
        content.innerHTML = `<section class="admin-section">
            ${this.adminHeading("工作区概览", "成员、资料、质量风险与恢复状态的统一入口")}
            <div class="metric-grid">
                ${this.adminMetric("活跃成员", data.users?.active ?? 0)}
                ${this.adminMetric("知识库", data.knowledge?.kbs ?? 0)}
                ${this.adminMetric("已登记资料", data.knowledge?.documents ?? 0)}
                ${this.adminMetric("可检索分块", data.knowledge?.chunks ?? 0)}
                ${this.adminMetric("未处理差评", data.quality?.unresolved_feedback ?? 0)}
                ${this.adminMetric("开放知识缺口", data.quality?.open_gaps ?? 0)}
                ${this.adminMetric("索引失败资料", data.knowledge?.failed_documents ?? 0)}
                ${this.adminMetric("待审批 MCP", data.security?.pending_mcp_approvals ?? 0)}
            </div>
            <div class="admin-row">
                <div class="admin-row-head">
                    <span class="admin-row-title">运行状态</span>
                    <span class="status-pill ${data.settings?.database_ok ? "ok" : "bad"}">${data.settings?.database_ok ? "数据库正常" : "数据库异常"}</span>
                </div>
                <p class="admin-row-text">当前操作者：${this.esc(data.settings?.authenticated_as || "-")} · 入库任务 ${Number(ingest.total || 0)} 个 · 处理中 ${Number(ingest.pending || 0)} 个</p>
                <div class="admin-row-actions">
                    ${Object.entries(byStatus).map(([status, count]) => `<span class="status-pill ${status === "failed" ? "bad" : status === "done" ? "ok" : "info"}">${this.esc(status)} ${Number(count || 0)}</span>`).join("") || '<span class="status-pill">暂无入库任务</span>'}
                    ${data.security?.restore_pending ? '<span class="status-pill warn">有待应用恢复包</span>' : '<span class="status-pill ok">无待恢复包</span>'}
                </div>
            </div>
        </section>`;
    }

    renderAdminRetrieval() {
        const content = this.el["admin-content"];
        const kbs = Array.isArray(this.knowledgeBases) ? this.knowledgeBases : [];
        const selectedKbId = this.currentKb?.id || kbs[0]?.id || "";
        const kbOptions = kbs.length
            ? kbs.map((kb) => `<option value="${this.esc(kb.id)}" ${kb.id === selectedKbId ? "selected" : ""}>${this.esc(kb.name)}${kb.is_default ? " · 默认" : ""}</option>`).join("")
            : '<option value="">默认知识库</option>';
        content.innerHTML = `<section class="admin-section retrieval-lab">
            ${this.adminHeading("检索调试台", "预演真实问答的检索链路：查询改写、混合召回、RRF 融合、门槛与重排。不生成回答，默认跳过 HyDE 模型扩展，不产生额外模型调用。")}
            <form id="retrieval-lab-form" class="retrieval-form">
                <label class="form-label" for="retrieval-lab-query">测试问题</label>
                <textarea id="retrieval-lab-query" class="form-control" rows="2" maxlength="2000" placeholder="例如：出差住宿标准是多少？" required></textarea>
                <div class="retrieval-controls">
                    <label class="retrieval-control"><span>知识库</span><select id="retrieval-lab-kb" class="form-control">${kbOptions}</select></label>
                    <label class="retrieval-control"><span>证据数</span><select id="retrieval-lab-topk" class="form-control"><option value="4">4 条</option><option value="8" selected>8 条</option><option value="12">12 条</option></select></label>
                    <button id="retrieval-lab-submit" class="btn btn-primary btn-sm" type="submit">运行诊断</button>
                </div>
            </form>
            <div id="retrieval-lab-result" class="retrieval-result" aria-live="polite">
                <div class="admin-empty">输入一个真实业务问题，查看每路召回命中了什么、为什么被保留或拦截。</div>
            </div>
        </section>`;
        content.querySelector("#retrieval-lab-form")?.addEventListener("submit", (event) => {
            event.preventDefault();
            this.runRetrievalInspection();
        });
    }

    async runRetrievalInspection() {
        const queryInput = this.el["admin-content"]?.querySelector("#retrieval-lab-query");
        const kbSelect = this.el["admin-content"]?.querySelector("#retrieval-lab-kb");
        const topKSelect = this.el["admin-content"]?.querySelector("#retrieval-lab-topk");
        const button = this.el["admin-content"]?.querySelector("#retrieval-lab-submit");
        const result = this.el["admin-content"]?.querySelector("#retrieval-lab-result");
        if (!queryInput || !result) return;
        const query = queryInput.value.trim();
        if (!query) {
            this.showAlert("请输入要诊断的检索问题", "error");
            queryInput.focus();
            return;
        }
        this.retrievalLastQuery = query;
        if (button) {
            button.disabled = true;
            button.textContent = "诊断中";
        }
        result.innerHTML = '<div class="admin-empty">正在运行真实检索链路</div>';
        try {
            const data = await this.api("/retrieval/inspect", {
                method: "POST",
                body: {
                    query,
                    kb_id: kbSelect?.value || null,
                    top_k: Number(topKSelect?.value || 8),
                },
            });
            this.renderRetrievalInspection(data);
        } catch (error) {
            result.innerHTML = `<div class="admin-empty">诊断失败：${this.esc(error.message)}</div>`;
        } finally {
            if (button) {
                button.disabled = false;
                button.textContent = "运行诊断";
            }
        }
    }

    retrievalTraceMarkup(data) {
        const trace = data.trace || {};
        const summary = data.summary || {};
        const strategy = data.strategy || {};
        const variants = Array.isArray(trace.variants) ? trace.variants : [];
        const variantResults = Array.isArray(trace.variant_results) ? trace.variant_results : [];
        const threshold = trace.threshold || {};
        const neighbor = trace.neighbor_expansion || {};
        const fusion = trace.fusion || {};
        const fmt = (value, digits = 3) => Number.isFinite(Number(value)) ? Number(value).toFixed(digits) : "—";
        const channelText = (hit) => {
            const channels = Array.isArray(hit.matched_channels) ? hit.matched_channels : [];
            return channels.map((channel) => channel === "vector" ? "向量" : channel === "keyword" ? "关键词" : channel).join(" + ") || "—";
        };
        const miniHit = (hit) => `<div class="retrieval-mini-hit">
            <span class="retrieval-mini-rank">#${this.esc(hit.rank)}</span>
            <span class="retrieval-mini-title">${this.esc(hit.title || hit.source || "资料")}</span>
            <span class="status-pill">${this.esc(channelText(hit))}</span>
            <span class="retrieval-mini-score">${fmt(hit.score)}</span>
        </div>`;
        const variantRows = variantResults.length ? variantResults.map((item, index) => `<details class="retrieval-variant" ${index === 0 ? "open" : ""}>
            <summary><span class="retrieval-stage-index">变体 ${index + 1}</span><span class="retrieval-variant-query">${this.esc(item.query)}</span><span class="status-pill info">${Number(item.hit_count || 0)} 条</span></summary>
            ${Array.isArray(item.top_hits) && item.top_hits.length ? item.top_hits.map(miniHit).join("") : '<div class="retrieval-mini-empty">这一路没有召回</div>'}
        </details>`).join("") : '<div class="retrieval-mini-empty">没有查询变体记录</div>';
        const fusionRows = Array.isArray(fusion.top_hits) && fusion.top_hits.length
            ? fusion.top_hits.slice(0, 3).map(miniHit).join("")
            : '<div class="retrieval-mini-empty">没有融合候选</div>';
        const thresholdText = threshold.applied
            ? `${threshold.mode === "keyword" ? "关键词门槛" : "语义门槛"}：最高 ${fmt(threshold.best_score)} / 要求 ${fmt(threshold.required, 2)}，${threshold.passed ? "通过" : "拦截"}`
            : "未启用最低分门槛";
        const neighborText = neighbor.enabled === false
            ? "已关闭邻块扩展"
            : `${Number(neighbor.before || 0)} 条 → ${Number(neighbor.after || 0)} 条${Number(neighbor.added || 0) > 0 ? `（补入 ${Number(neighbor.added)} 条邻块）` : ""}`;
        const sufficiencyText = summary.sufficiency === true
            ? "充分"
            : summary.sufficiency === false
                ? "证据不足"
                : "未启用或无需判定";
        const gate = data.answer_gate || null;
        const gateAvailable = Boolean(gate && gate.would_answer !== null && gate.would_answer !== undefined);
        const gatePassed = gateAvailable && gate.would_answer === true;
        const gateReason = {
            lexical_coverage: "问题词面覆盖达到摘录门槛",
            semantic_rescue: "词面覆盖不足，但语义补判达到门槛",
            insufficient_evidence: "词面覆盖与语义补判都未达到摘录门槛",
            semantic_rescue_unavailable: "词面覆盖不足，且语义补判不可用",
            check_failed: "摘录证据门检查失败，按保守策略不回显通过",
        }[gate?.reason] || gate?.reason || "";
        const gateText = gate?.mode === "structured"
            ? `命中结构化条目计数（${Number(gate.entry_count || 0)} 条），实际回答会直接按元数据作答。`
            : gateAvailable
            ? `摘录证据门${gatePassed ? "通过" : "拦截"}：词面覆盖 ${Math.round(Number(gate.best_query_coverage || 0) * 100)}%（要求 ${Math.round(Number(gate.min_query_coverage || 0) * 100)}%）${gate.semantic_similarity !== null && gate.semantic_similarity !== undefined ? `，语义补判 ${fmt(gate.semantic_similarity)}（要求 ${fmt(gate.semantic_threshold, 2)}）` : ""}；${gateReason}。`
            : gate?.reason === "check_failed"
                ? "摘录证据门检查失败；这不是“通过”，实际回答会按保守策略处理。"
                : "当前为生成模式，不作摘录词面拦截；最终答案仍会经过引用与事实校验。";
        const strategyPills = [
            ["混合检索", Boolean(summary.hybrid_enabled)],
            ["多路召回", Boolean(strategy.multiquery_enabled)],
            ["复杂问拆解", Boolean(strategy.complex_query_expansion)],
            ["邻块扩展", Boolean(strategy.neighbor_expand)],
            ["重排", Boolean(summary.rerank_applied)],
        ].map(([label, enabled]) => `<span class="status-pill ${enabled ? "ok" : ""}">${label} · ${enabled ? "开" : "关"}</span>`).join("");
        return `<div class="retrieval-strategies">${strategyPills}</div>
        <div class="retrieval-stages">
            <details class="retrieval-stage" open>
                <summary><span class="retrieval-stage-index">1</span><strong>查询改写</strong><span class="status-pill">${variants.length} 路</span></summary>
                <div class="retrieval-variant-list">${variantRows}</div>
            </details>
            <details class="retrieval-stage">
                <summary><span class="retrieval-stage-index">2</span><strong>RRF 融合</strong><span class="status-pill info">${Number(fusion.fused_count || 0)} 个候选</span></summary>
                <div class="retrieval-mini-list">${fusionRows}</div>
            </details>
            <details class="retrieval-stage" ${threshold.passed === false ? "open" : ""}>
                <summary><span class="retrieval-stage-index">3</span><strong>相关度门槛</strong><span class="status-pill ${threshold.applied && threshold.passed === false ? "bad" : threshold.applied ? "ok" : ""}">${threshold.applied ? (threshold.passed ? "通过" : "拦截") : "关闭"}</span></summary>
                <p class="retrieval-stage-note">${this.esc(thresholdText)}</p>
            </details>
            <details class="retrieval-stage">
                <summary><span class="retrieval-stage-index">4</span><strong>邻块扩展</strong><span class="status-pill">${Number(neighbor.after || 0)} 条</span></summary>
                <p class="retrieval-stage-note">${this.esc(neighborText)}</p>
            </details>
            <details class="retrieval-stage">
                <summary><span class="retrieval-stage-index">5</span><strong>重排与检索充分性</strong><span class="status-pill ${summary.rerank_applied ? "ok" : ""}">${summary.rerank_applied ? "已重排" : "未重排"}</span></summary>
                <p class="retrieval-stage-note">初检 ${Number(summary.pre_rerank_count || 0)} 条 → 最终 ${Number(summary.final_count || 0)} 条${Number(summary.rerank_dropped || 0) > 0 ? `，重排过滤 ${Number(summary.rerank_dropped)} 条` : ""}；充分性检查：${this.esc(sufficiencyText)}。</p>
            </details>
            <details class="retrieval-stage" ${gateAvailable && !gatePassed ? "open" : ""}>
                <summary><span class="retrieval-stage-index">6</span><strong>回答前证据门</strong><span class="status-pill ${gateAvailable ? (gatePassed ? "ok" : "bad") : ""}">${gateAvailable ? (gatePassed ? "通过" : "拦截") : "不适用"}</span></summary>
                <p class="retrieval-stage-note">${this.esc(gateText)}</p>
            </details>
        </div>`;
    }

    renderRetrievalInspection(data) {
        const box = this.el["admin-content"]?.querySelector("#retrieval-lab-result");
        if (!box) return;
        const summary = data.summary || {};
        const decision = data.decision || {};
        const timings = data.timings || {};
        const hits = Array.isArray(data.reranked) ? data.reranked : [];
        const fmt = (value, digits = 3) => Number.isFinite(Number(value)) ? Number(value).toFixed(digits) : "—";
        const hitMarkup = hits.map((hit) => {
            const channelBadges = [];
            if (hit.vector_rank !== null && hit.vector_rank !== undefined) {
                channelBadges.push(`<span class="status-pill info">向量 #${Number(hit.vector_rank) + 1} · ${fmt(hit.vector_score)}</span>`);
            }
            if (hit.keyword_rank !== null && hit.keyword_rank !== undefined) {
                channelBadges.push(`<span class="status-pill warn">关键词 #${Number(hit.keyword_rank) + 1} · ${fmt(hit.keyword_score)}</span>`);
            }
            if (hit.rerank_score !== null && hit.rerank_score !== undefined) {
                channelBadges.push(`<span class="status-pill ok">重排 · ${fmt(hit.rerank_score)}</span>`);
            }
            if (hit.source_diversity_guard) {
                channelBadges.push('<span class="status-pill">来源多样性保底</span>');
            }
            const location = [
                hit.source,
                hit.page !== null && hit.page !== undefined && hit.page !== "" ? `第 ${hit.page} 页/节` : "",
                hit.section || "",
            ].filter(Boolean).join(" · ");
            return `<article class="retrieval-hit">
                <div class="retrieval-hit-head">
                    <div class="retrieval-hit-title"><span class="retrieval-hit-rank">${Number(hit.rank || 0)}</span><strong>${this.esc(hit.title || hit.source || "资料")}</strong></div>
                    <span class="retrieval-hit-score">${fmt(hit.rerank_score ?? hit.score)}</span>
                </div>
                <div class="retrieval-hit-meta">${this.esc(location || "来源未标注")}${hit.fusion_rank !== null && hit.fusion_rank !== undefined ? ` · RRF #${Number(hit.fusion_rank) + 1}` : ""}</div>
                <div class="retrieval-hit-channels">${channelBadges.join("") || '<span class="status-pill">直接召回</span>'}</div>
                <p class="retrieval-excerpt">${this.esc(hit.text || "")}${hit.text_truncated ? "…" : ""}</p>
            </article>`;
        }).join("");
        const decisionClass = decision.answerable ? "ok" : "warn";
        const decisionLabel = decision.answerable ? "进入回答阶段" : "已提前拦截";
        box.innerHTML = `<div class="retrieval-summary-card">
            <div class="retrieval-decision">
                <div>
                    <span class="status-pill ${decisionClass}">${decisionLabel}</span>
                    <h4>${this.esc(decision.message || "未返回诊断结论")}</h4>
                    <p>问题：${this.esc(data.query || this.retrievalLastQuery || "")} · 知识库：${this.esc(data.kb?.name || "默认")}</p>
                </div>
                <span class="retrieval-total-time">${this.esc(this.durationLabel(timings.total_ms))}</span>
            </div>
            <div class="metric-grid retrieval-metrics">
                ${this.adminMetric("查询变体", Number(summary.variant_count || 0))}
                ${this.adminMetric("初检候选", Number(summary.pre_rerank_count || 0))}
                ${this.adminMetric("最终证据", Number(summary.final_count || 0))}
                ${this.adminMetric("命中来源", Number(summary.distinct_sources || 0))}
            </div>
        </div>
        ${this.retrievalTraceMarkup(data)}
        ${this.conflictMarkup(data.conflicts || [])}
        <div class="retrieval-final-head">
            <div><h4>最终证据</h4><p>按最终上下文顺序展示；每条标明来自向量路、关键词路还是重排结果。</p></div>
            <button class="btn btn-secondary btn-sm" type="button" data-retrieval-ask>用这个问题去问答</button>
        </div>
        <div class="retrieval-hit-list">${hitMarkup || `<div class="admin-empty">${this.esc(decision.message || "没有可展示的证据片段")}</div>`}</div>`;
        box.querySelector("[data-retrieval-ask]")?.addEventListener("click", () => {
            this.closeAllModals();
            this.el["chat-input"].value = data.query || this.retrievalLastQuery || "";
            this.el["chat-input"].focus();
            this.el["chat-input"].dispatchEvent(new Event("input"));
        });
    }

    renderAdminQuality(data) {
        const content = this.el["admin-content"];
        const feedback = data.feedback || [];
        const gaps = data.knowledge_gaps || [];
        const stats = data.stats || {};
        content.innerHTML = `<section class="admin-section">
            ${this.adminHeading("质量治理", "逐条处理差评、修正知识缺口，并把问题转成可回归的资料")}
            <div class="metric-grid">
                ${this.adminMetric("差评率", `${Math.round(Number(stats.bad_rate || 0) * 100)}%`)}
                ${this.adminMetric("未处理差评", stats.unresolved_feedback ?? 0)}
                ${this.adminMetric("开放缺口", stats.open_gaps ?? 0)}
                ${this.adminMetric("反馈总量", stats.feedback_total ?? 0)}
            </div>
            <div>
                <div class="admin-section-head"><div><h3>待处理差评</h3><p>处理时可补充纠正结论；未解决的缺资料问题会同步进入知识缺口。</p></div></div>
                <div class="admin-list">
                    ${feedback.length ? feedback.map((item) => `<article class="admin-row" data-admin-feedback="${this.esc(item.id)}">
                        <div class="admin-row-head">
                            <span class="admin-row-title">${this.esc(item.query)}</span>
                            <span class="status-pill ${item.resolved ? "ok" : "warn"}">${item.resolved ? "已处理" : "待处理"}</span>
                        </div>
                        <p class="admin-row-text">${this.esc(item.answer || "无回答快照")}</p>
                        <div class="admin-row-actions">
                            <span class="status-pill">${this.esc(item.question_type || "未分类")}</span>
                            ${item.citation_issue ? '<span class="status-pill bad">引用问题</span>' : ""}
                            ${item.missing_source ? '<span class="status-pill warn">缺资料</span>' : ""}
                            <span class="admin-row-meta">${this.esc(this.formatAdminTime(item.created_at))}</span>
                        </div>
                        ${item.correction ? `<p class="admin-row-text">纠正：${this.esc(item.correction)}</p>` : ""}
                        <textarea class="form-control" rows="2" maxlength="2000" data-feedback-resolution="${this.esc(item.id)}" placeholder="处理说明">${this.esc(item.correction || "")}</textarea>
                        <div class="admin-row-actions">
                            <button class="btn btn-ghost btn-sm" type="button" data-feedback-resolve="true" data-id="${this.esc(item.id)}">标记已处理</button>
                            <button class="btn btn-ghost btn-sm" type="button" data-feedback-resolve="false" data-id="${this.esc(item.id)}">重新打开</button>
                            <button class="btn btn-secondary btn-sm" type="button" data-feedback-gap="${this.esc(item.id)}">转为知识缺口</button>
                        </div>
                    </article>`).join("") : '<div class="admin-empty">暂无差评，质量队列为空</div>'}
                </div>
            </div>
            <div>
                <div class="admin-section-head"><div><h3>知识缺口</h3><p>拒答和缺资料反馈会在这里沉淀，处理后才能形成闭环。</p></div></div>
                <div class="admin-list">
                    ${gaps.length ? gaps.map((item) => `<article class="admin-row" data-admin-gap="${this.esc(item.id)}">
                        <div class="admin-row-head">
                            <span class="admin-row-title">${this.esc(item.query)}</span>
                            <span class="status-pill warn">${this.esc(item.status)}</span>
                        </div>
                        <p class="admin-row-text">${this.esc(item.detail || item.answer || "等待补充依据")}</p>
                        <div class="admin-row-actions">
                            <span class="status-pill">${this.esc(item.reason || "refused")}</span>
                            <span class="admin-row-meta">${this.esc(this.formatAdminTime(item.created_at))}</span>
                        </div>
                        <div class="admin-form-grid">
                            <select class="form-control" data-gap-status="${this.esc(item.id)}" aria-label="缺口状态">
                                ${["open", "in_progress", "resolved", "dismissed"].map((status) => `<option value="${status}" ${item.status === status ? "selected" : ""}>${status}</option>`).join("")}
                            </select>
                            <input class="form-control" data-gap-resolution="${this.esc(item.id)}" maxlength="4000" value="${this.esc(item.resolution || "")}" placeholder="处理结论或补充资料说明">
                        </div>
                        <div class="admin-row-actions"><button class="btn btn-primary btn-sm" type="button" data-gap-save="${this.esc(item.id)}">保存处理结果</button></div>
                    </article>`).join("") : '<div class="admin-empty">暂无知识缺口</div>'}
                </div>
            </div>
        </section>`;
        content.querySelectorAll("[data-feedback-resolve]").forEach((button) => {
            button.addEventListener("click", () => this.resolveAdminFeedback(button.dataset.id, button.dataset.feedbackResolve === "true", false, button));
        });
        content.querySelectorAll("[data-feedback-gap]").forEach((button) => {
            button.addEventListener("click", () => this.resolveAdminFeedback(button.dataset.feedbackGap, true, true, button));
        });
        content.querySelectorAll("[data-gap-save]").forEach((button) => {
            button.addEventListener("click", () => this.saveAdminGap(button.dataset.gapSave, button));
        });
    }

    async resolveAdminFeedback(feedbackId, resolved, createGap, button) {
        button.disabled = true;
        try {
            const resolution = this.el["admin-content"].querySelector(`[data-feedback-resolution="${CSS.escape(feedbackId)}"]`)?.value.trim() || "";
            await this.api(`/feedback/${encodeURIComponent(feedbackId)}/resolve`, {
                method: "PATCH",
                body: { resolved, resolution, create_gap: createGap },
            });
            this.showAlert(createGap ? "已创建知识缺口" : "反馈状态已更新");
            await this.openAdminTab("quality");
        } catch (error) {
            this.showAlert(`处理失败：${error.message}`, "error");
        } finally {
            button.disabled = false;
        }
    }

    async saveAdminGap(gapId, button) {
        button.disabled = true;
        try {
            const status = this.el["admin-content"].querySelector(`[data-gap-status="${CSS.escape(gapId)}"]`)?.value || "open";
            const resolution = this.el["admin-content"].querySelector(`[data-gap-resolution="${CSS.escape(gapId)}"]`)?.value.trim() || "";
            await this.api(`/knowledge-gaps/${encodeURIComponent(gapId)}`, {
                method: "PATCH",
                body: { status, resolution },
            });
            this.showAlert("知识缺口已更新");
            await this.openAdminTab("quality");
        } catch (error) {
            this.showAlert(`更新失败：${error.message}`, "error");
        } finally {
            button.disabled = false;
        }
    }

    async loadAdminTeam() {
        const content = this.el["admin-content"];
        const [usersData, mcpData] = await Promise.all([
            this.api("/team/users"),
            this.api("/team/mcp-servers"),
        ]);
        let membersData = { members: [], error: "" };
        if (this.currentKb?.id) {
            try {
                membersData = await this.api(`/team/kbs/${encodeURIComponent(this.currentKb.id)}/members`);
            } catch (error) {
                membersData = { members: [], error: error.message };
            }
        }
        this.adminTeamData = {
            users: usersData.users || [],
            servers: mcpData.servers || [],
            members: membersData.members || [],
            membersError: membersData.error || "",
        };
        const teamMode = Boolean(this.authStatus?.team_mode);
        const memberIds = new Set(this.adminTeamData.members.map((member) => member.id));
        const shareableUsers = this.adminTeamData.users.filter((user) => user.is_active && !memberIds.has(user.id));
        content.innerHTML = `<section class="admin-section">
            ${this.adminHeading("团队与权限", "管理成员角色、知识库共享和 MCP 工具审批")}
            ${teamMode ? `<form id="admin-create-user" class="admin-row">
                <div class="admin-row-head"><span class="admin-row-title">新增成员</span><span class="status-pill info">团队模式</span></div>
                <div class="admin-form-grid">
                    <input class="form-control" name="username" minlength="2" maxlength="50" placeholder="用户名" required>
                    <input class="form-control" name="email" type="email" maxlength="255" placeholder="邮箱" required>
                    <input class="form-control" name="password" type="password" minlength="8" maxlength="128" placeholder="初始密码（至少 8 位）" required>
                    <input class="form-control" name="department" maxlength="100" placeholder="部门（可选）">
                    <select class="form-control" name="role"><option value="viewer">viewer · 只读</option><option value="editor">editor · 可编辑</option><option value="admin">admin · 管理员</option></select>
                    <button class="btn btn-primary btn-sm" type="submit">创建成员</button>
                </div>
                <div class="admin-row-meta" data-admin-team-result></div>
            </form>` : '<div class="admin-row"><p class="admin-row-text">当前是本地单用户模式。设置 <code>ZHIGE_AUTH_MODE=team</code> 并重启后，可创建成员和分配角色。</p></div>'}
            <div class="admin-row">
                <table class="admin-table">
                    <thead><tr><th>成员</th><th>部门</th><th>角色</th><th>启用</th><th></th></tr></thead>
                    <tbody>${this.adminTeamData.users.map((user) => `<tr data-admin-user="${this.esc(user.id)}">
                        <td><strong>${this.esc(user.username)}</strong><div class="admin-row-meta">${this.esc(user.email)}</div></td>
                        <td>${this.esc(user.department || "—")}</td>
                        <td><select class="form-control" data-user-role ${teamMode ? "" : "disabled"}><option value="viewer" ${user.role === "viewer" ? "selected" : ""}>viewer</option><option value="editor" ${user.role === "editor" ? "selected" : ""}>editor</option><option value="admin" ${user.role === "admin" ? "selected" : ""}>admin</option></select></td>
                        <td><input type="checkbox" data-user-active ${user.is_active ? "checked" : ""} ${teamMode ? "" : "disabled"} aria-label="启用 ${this.esc(user.username)}"></td>
                        <td><button class="btn btn-ghost btn-sm" type="button" data-user-save="${this.esc(user.id)}" ${teamMode ? "" : "disabled"}>保存</button></td>
                    </tr>`).join("")}</tbody>
                </table>
            </div>
            <div class="admin-row">
                <div class="admin-row-head"><span class="admin-row-title">知识库共享 · ${this.esc(this.currentKb?.name || "未选择知识库")}</span><span class="status-pill">${this.esc(this.currentKb?.access_role || "")}</span></div>
                ${membersData.error ? `<p class="admin-row-text">成员加载失败：${this.esc(membersData.error)}</p>` : ""}
                <div class="admin-row-actions">${this.adminTeamData.members.length ? this.adminTeamData.members.map((member) => `<span class="status-pill">${this.esc(member.username)} · ${this.esc(member.access_role)}</span>`).join("") : '<span class="admin-row-meta">暂无共享成员</span>'}</div>
                ${teamMode && this.currentKb ? `<form id="admin-share-form" class="admin-form-grid">
                    <select class="form-control" name="user_id"><option value="">选择成员</option>${shareableUsers.map((user) => `<option value="${this.esc(user.id)}">${this.esc(user.username)} · ${this.esc(user.email)}</option>`).join("")}</select>
                    <select class="form-control" name="role"><option value="viewer">只读</option><option value="editor">可编辑</option></select>
                    <button class="btn btn-secondary btn-sm" type="submit">共享当前知识库</button>
                </form>` : ""}
                <div class="admin-row-actions">${this.adminTeamData.members.filter((member) => member.member_id).map((member) => `<button class="btn btn-ghost btn-sm" type="button" data-member-remove="${this.esc(member.member_id)}">移除 ${this.esc(member.username)}</button>`).join("")}</div>
            </div>
            <div class="admin-row">
                <div class="admin-row-head"><span class="admin-row-title">MCP 工具审批</span><span class="status-pill warn">${this.adminTeamData.servers.filter((server) => server.approval_status === "pending").length} 个待审批</span></div>
                <div class="admin-list">${this.adminTeamData.servers.length ? this.adminTeamData.servers.map((server) => `<article class="admin-row" data-admin-mcp="${this.esc(server.id)}">
                    <div class="admin-row-head"><span class="admin-row-title">${this.esc(server.name)}</span><span class="status-pill ${server.approval_status === "approved" ? "ok" : server.approval_status === "rejected" ? "bad" : "warn"}">${this.esc(server.approval_status || "pending")}</span></div>
                    <code class="admin-row-meta">${this.esc(server.command)}</code>
                    <div class="admin-form-grid">
                        <input class="form-control span-2" data-mcp-reason="${this.esc(server.id)}" maxlength="1000" placeholder="审批备注或拒绝原因">
                        <div class="admin-row-actions span-2">
                            <button class="btn btn-primary btn-sm" type="button" data-mcp-decision="approved" data-id="${this.esc(server.id)}">批准</button>
                            <button class="btn btn-ghost btn-sm" type="button" data-mcp-decision="rejected" data-id="${this.esc(server.id)}">拒绝</button>
                        </div>
                    </div>
                </article>`).join("") : '<div class="admin-empty">暂无 MCP 连接</div>'}</div>
            </div>
        </section>`;
        content.querySelector("#admin-create-user")?.addEventListener("submit", (event) => {
            event.preventDefault();
            this.createAdminUser(event.currentTarget);
        });
        content.querySelectorAll("[data-user-save]").forEach((button) => {
            button.addEventListener("click", () => this.saveAdminUser(button.dataset.userSave, button));
        });
        content.querySelector("#admin-share-form")?.addEventListener("submit", (event) => {
            event.preventDefault();
            this.shareAdminKb(event.currentTarget);
        });
        content.querySelectorAll("[data-member-remove]").forEach((button) => {
            button.addEventListener("click", () => this.removeAdminKbMember(button.dataset.memberRemove, button));
        });
        content.querySelectorAll("[data-mcp-decision]").forEach((button) => {
            button.addEventListener("click", () => this.decideAdminMcp(button.dataset.id, button.dataset.mcpDecision, button));
        });
    }

    async createAdminUser(form) {
        if (!form.reportValidity()) return;
        const button = form.querySelector("button[type=submit]");
        const result = form.querySelector("[data-admin-team-result]");
        button.disabled = true;
        result.textContent = "正在创建成员";
        const data = new FormData(form);
        try {
            await this.api("/team/users", {
                method: "POST",
                body: {
                    username: String(data.get("username") || "").trim(),
                    email: String(data.get("email") || "").trim(),
                    password: String(data.get("password") || ""),
                    department: String(data.get("department") || "").trim(),
                    role: String(data.get("role") || "viewer"),
                },
            });
            this.showAlert("成员已创建");
            await this.loadAdminTeam();
        } catch (error) {
            result.textContent = `创建失败：${error.message}`;
        } finally {
            button.disabled = false;
        }
    }

    async saveAdminUser(userId, button) {
        const row = this.el["admin-content"].querySelector(`[data-admin-user="${CSS.escape(userId)}"]`);
        if (!row) return;
        button.disabled = true;
        try {
            await this.api(`/team/users/${encodeURIComponent(userId)}`, {
                method: "PATCH",
                body: {
                    role: row.querySelector("[data-user-role]").value,
                    is_active: row.querySelector("[data-user-active]").checked,
                },
            });
            this.showAlert("成员权限已更新");
            await this.loadAdminTeam();
        } catch (error) {
            this.showAlert(`更新成员失败：${error.message}`, "error");
        } finally {
            button.disabled = false;
        }
    }

    async shareAdminKb(form) {
        if (!this.currentKb?.id) return;
        const data = new FormData(form);
        const userId = String(data.get("user_id") || "");
        if (!userId) {
            this.showAlert("请选择要共享的成员", "error");
            return;
        }
        const button = form.querySelector("button[type=submit]");
        button.disabled = true;
        try {
            await this.api(`/team/kbs/${encodeURIComponent(this.currentKb.id)}/members`, {
                method: "POST",
                body: { user_id: userId, role: String(data.get("role") || "viewer") },
            });
            this.showAlert("知识库共享已更新");
            await this.loadAdminTeam();
        } catch (error) {
            this.showAlert(`共享失败：${error.message}`, "error");
        } finally {
            button.disabled = false;
        }
    }

    async removeAdminKbMember(memberId, button) {
        if (!this.currentKb?.id || !confirm("移除这个成员的知识库访问权限？")) return;
        button.disabled = true;
        try {
            await this.api(`/team/kbs/${encodeURIComponent(this.currentKb.id)}/members/${encodeURIComponent(memberId)}`, { method: "DELETE" });
            this.showAlert("已移除共享权限");
            await this.loadAdminTeam();
        } catch (error) {
            this.showAlert(`移除失败：${error.message}`, "error");
        } finally {
            button.disabled = false;
        }
    }

    async decideAdminMcp(serverId, decision, button) {
        button.disabled = true;
        try {
            const reason = this.el["admin-content"].querySelector(`[data-mcp-reason="${CSS.escape(serverId)}"]`)?.value.trim() || "";
            await this.api(`/team/mcp-servers/${encodeURIComponent(serverId)}/decision`, {
                method: "POST",
                body: { decision, reason },
            });
            this.showAlert(decision === "approved" ? "MCP 连接已批准" : "MCP 连接已拒绝");
            this.mcpServers = [];
            await this.loadAdminTeam();
        } catch (error) {
            this.showAlert(`审批失败：${error.message}`, "error");
        } finally {
            button.disabled = false;
        }
    }

    async loadAdminAudit() {
        const content = this.el["admin-content"];
        const data = await this.api("/admin/audit?limit=200");
        const labels = {
            document_delete: "删除资料", document_status: "资料状态", document_reindex: "重索引",
            kb_share: "知识库共享", feedback_resolve: "处理差评", knowledge_gap_update: "知识缺口",
            backup_export: "导出备份", backup_restore: "恢复包", mcp_approve: "MCP 审批",
            config_change: "配置变更", evaluation_run: "运行评估",
            user_disable: "停用成员", user_enable: "启用成员",
        };
        content.innerHTML = `<section class="admin-section">
            ${this.adminHeading("审计日志", "追踪资料、权限、审批、备份和质量治理操作", '<button class="btn btn-ghost btn-sm" id="admin-audit-refresh" type="button">刷新</button>')}
            <input class="form-control" id="admin-audit-filter" type="search" placeholder="按动作、操作者或资源筛选">
            <div class="admin-list">${data.items?.length ? data.items.map((item) => `<article class="admin-row" data-audit-row data-search="${this.esc(`${item.action} ${item.user_id || ""} ${item.resource || ""}`)}">
                <div class="admin-row-head"><span class="admin-row-title">${this.esc(labels[item.action] || item.action)}</span><span class="status-pill ${item.success ? "ok" : "bad"}">${item.success ? "成功" : "失败"}</span></div>
                <div class="admin-row-actions"><span class="status-pill">${this.esc(item.action)}</span><span class="admin-row-meta">${this.esc(this.formatAdminTime(item.created_at))}</span></div>
                <p class="admin-row-text">操作者 ${this.esc(item.user_id || "—")} · 资源 ${this.esc(item.resource || "—")}${item.error ? ` · ${this.esc(item.error)}` : ""}</p>
                ${Object.keys(item.details || {}).length ? `<pre class="admin-code">${this.esc(JSON.stringify(item.details, null, 2))}</pre>` : ""}
            </article>`).join("") : '<div class="admin-empty">暂无审计记录</div>'}</div>
        </section>`;
        content.querySelector("#admin-audit-refresh")?.addEventListener("click", () => this.openAdminTab("audit"));
        content.querySelector("#admin-audit-filter")?.addEventListener("input", (event) => {
            const keyword = event.target.value.trim().toLowerCase();
            content.querySelectorAll("[data-audit-row]").forEach((row) => {
                row.hidden = Boolean(keyword) && !String(row.dataset.search || "").toLowerCase().includes(keyword);
            });
        });
    }

    renderAdminEvaluation(data) {
        const content = this.el["admin-content"];
        const reports = data.reports || [];
        const percent = (value) => Number.isFinite(Number(value))
            ? `${(Number(value) * 100).toFixed(Number(value) === 1 ? 0 : 1)}%`
            : "—";
        const metricCard = (summary, title, meta, path = "") => {
            const verifiability = summary?.verifiability || {};
            const latency = Number(summary?.avg_latency_ms);
            return `<article class="admin-row">
                <div class="admin-row-head"><span class="admin-row-title">${this.esc(title)}</span><span class="status-pill ${Number(summary?.retrieval_hit_rate) >= 0.8 ? "ok" : "warn"}">${this.esc(String(summary?.samples || 0))} 题</span></div>
                <div class="admin-row-meta">${this.esc(meta || path || "评估报告")}</div>
                <div class="metric-grid">
                    <div class="metric-card"><span>检索命中</span><strong>${percent(summary?.retrieval_hit_rate)}</strong></div>
                    <div class="metric-card"><span>关键词覆盖</span><strong>${percent(summary?.avg_keyword_coverage)}</strong></div>
                    <div class="metric-card"><span>可验证回答</span><strong>${percent(verifiability.verified_rate)}</strong></div>
                    <div class="metric-card"><span>平均耗时</span><strong>${Number.isFinite(latency) ? `${Math.round(latency)} ms` : "—"}</strong></div>
                </div>
                <details><summary class="admin-row-meta">查看完整指标与逐题明细</summary><pre class="admin-code">${this.esc(JSON.stringify(summary, null, 2))}</pre></details>
            </article>`;
        };
        content.innerHTML = `<section class="admin-section">
            ${this.adminHeading("评估与回归", "把差评导出为评估集后，用同一套指标验证检索和回答是否退化", '<button class="btn btn-primary btn-sm" id="admin-eval-run" type="button">运行评估</button>')}
            ${this.evaluationResult ? metricCard(this.evaluationResult, "本次运行结果", `${this.evaluationResult.kb?.name || this.currentKb?.name || "默认知识库"} · ${this.formatAdminTime(new Date().toISOString())}`, this.evaluationResult.archive_path) : ""}
            <div class="admin-list">${reports.length ? reports.map((report) => metricCard(report.summary || { samples: 0 }, report.name, `${this.formatAdminTime(report.updated_at)} · ${Math.max(1, Math.round(Number(report.size || 0) / 1024))} KB`, report.path)).join("") : '<div class="admin-empty">还没有评估报告。准备当前知识库的评估集后运行。</div>'}</div>
        </section>`;
        content.querySelector("#admin-eval-run")?.addEventListener("click", (event) => this.runAdminEvaluation(event.currentTarget));
    }

    async runAdminEvaluation(button) {
        button.disabled = true;
        button.textContent = "评估运行中";
        const content = this.el["admin-content"];
        let status = content.querySelector("[data-eval-status]");
        if (!status) {
            status = document.createElement("div");
            status.dataset.evalStatus = "";
            status.className = "admin-empty";
            content.prepend(status);
        }
        status.textContent = "正在逐题运行检索与回答，可能需要几分钟。页面保持可用。";
        try {
            const query = this.currentKb?.id
                ? `?kb_id=${encodeURIComponent(this.currentKb.id)}`
                : "";
            this.evaluationResult = await this.api(`/eval/run${query}`, { method: "POST" });
            this.showAlert("评估已完成");
            this.renderAdminEvaluation(await this.api("/admin/evaluations"));
        } catch (error) {
            status.textContent = `评估失败：${error.message}`;
            button.disabled = false;
            button.textContent = "运行评估";
        }
    }

    renderAdminBackup(data) {
        const content = this.el["admin-content"];
        const pending = data.pending;
        const backups = data.backups || [];
        content.innerHTML = `<section class="admin-section">
            ${this.adminHeading("备份与恢复", "备份运行数据与原文，恢复包在服务重启前保持隔离", '<button class="btn btn-primary btn-sm" id="admin-backup-create" type="button">立即备份</button>')}
            <div class="admin-row">
                <div class="admin-row-head"><span class="admin-row-title">备份安全边界</span><span class="status-pill ok">秘密排除</span></div>
                <p class="admin-row-text">包含数据库、向量索引、原文、评估集和知识图谱；不打包 .env、API Key、Cookie 或浏览器数据。账号口令摘要随数据库用于恢复团队账号，备份文件应按敏感数据保管。</p>
            </div>
            ${pending ? `<div class="admin-row">
                <div class="admin-row-head"><span class="admin-row-title">待应用恢复包</span><span class="status-pill warn">等待重启</span></div>
                <p class="admin-row-text">${this.esc(pending.original_name || "backup.zip")} · ${this.esc(this.formatAdminTime(pending.created_at))} · ${this.esc(String(pending.token || "").slice(0, 10))}</p>
                <div class="admin-row-actions"><button class="btn btn-ghost btn-sm" id="admin-restore-cancel" type="button">取消待恢复包</button></div>
            </div>` : ""}
            <div class="admin-row">
                <div class="admin-row-head"><span class="admin-row-title">恢复工作区</span><span class="status-pill info">需二次确认</span></div>
                <form id="admin-restore-form" class="admin-form-grid">
                    <input class="form-control span-2" id="admin-restore-file" type="file" accept=".zip,application/zip" required>
                    <input class="form-control span-2" id="admin-restore-confirm" maxlength="7" placeholder="输入 RESTORE 确认" required>
                    <button class="btn btn-secondary btn-sm" type="submit">校验并暂存恢复包</button>
                </form>
                <div class="admin-row-meta" data-restore-result>恢复前会自动再生成一份当前数据备份。</div>
            </div>
            <div class="admin-row">
                <div class="admin-row-head"><span class="admin-row-title">最近备份</span><span class="status-pill">${backups.length} 个</span></div>
                <div class="admin-list">${backups.length ? backups.map((backup) => `<div class="admin-row-head">
                    <a href="${this.esc(backup.download_url)}" download>${this.esc(backup.name)}</a>
                    <span class="admin-row-meta">${Math.max(1, Math.round(Number(backup.size || 0) / 1024 / 1024))} MB · ${this.esc(this.formatAdminTime(backup.created_at))}</span>
                </div>`).join("") : '<div class="admin-empty">还没有备份</div>'}</div>
            </div>
            ${data.last ? `<div class="admin-row"><div class="admin-row-head"><span class="admin-row-title">上次恢复记录</span><span class="status-pill">${this.esc(data.last.status || "unknown")}</span></div><pre class="admin-code">${this.esc(JSON.stringify(data.last, null, 2))}</pre></div>` : ""}
        </section>`;
        content.querySelector("#admin-backup-create")?.addEventListener("click", (event) => this.createAdminBackup(event.currentTarget));
        content.querySelector("#admin-restore-form")?.addEventListener("submit", (event) => {
            event.preventDefault();
            this.stageAdminRestore(event.currentTarget);
        });
        content.querySelector("#admin-restore-cancel")?.addEventListener("click", () => this.cancelAdminRestore());
    }

    async createAdminBackup(button) {
        button.disabled = true;
        button.textContent = "正在备份";
        try {
            const result = await this.api("/admin/backup", { method: "POST" });
            this.showAlert(`备份完成 · ${Math.max(1, Math.round(Number(result.size || 0) / 1024 / 1024))} MB`);
            await this.openAdminTab("backup");
        } catch (error) {
            this.showAlert(`备份失败：${error.message}`, "error");
        } finally {
            button.disabled = false;
            button.textContent = "立即备份";
        }
    }

    async stageAdminRestore(form) {
        const file = this.el["admin-restore-file"].files?.[0];
        const confirmText = this.el["admin-restore-confirm"].value.trim();
        const resultBox = form.querySelector("[data-restore-result]");
        if (!file) {
            resultBox.textContent = "请选择 ZIP 恢复包";
            return;
        }
        if (confirmText.toUpperCase() !== "RESTORE") {
            resultBox.textContent = "请输入 RESTORE 确认恢复";
            return;
        }
        const body = new FormData();
        body.append("file", file);
        body.append("confirm", confirmText);
        const button = form.querySelector("button[type=submit]");
        button.disabled = true;
        resultBox.textContent = "正在校验恢复包";
        try {
            const result = await this.api("/admin/restore", { method: "POST", body, raw: true });
            resultBox.textContent = result.message || "恢复包已暂存，请重启服务";
            this.showAlert("恢复包校验通过，将在重启时应用");
            await this.openAdminTab("backup");
        } catch (error) {
            resultBox.textContent = `恢复包校验失败：${error.message}`;
        } finally {
            button.disabled = false;
        }
    }

    async cancelAdminRestore() {
        if (!confirm("取消待应用的恢复包？当前工作区不会改变。")) return;
        try {
            await this.api("/admin/restore", { method: "DELETE" });
            this.showAlert("待恢复包已取消");
            await this.openAdminTab("backup");
        } catch (error) {
            this.showAlert(`取消失败：${error.message}`, "error");
        }
    }

    setSidebarOpen(open) {
        document.body.classList.toggle("sidebar-open", !!open);
        this.el["sidebar-open"]?.setAttribute("aria-expanded", String(!!open));
    }

    async openSettings() {
        this.setSettingsResult("");
        try {
            const settings = await this.api("/settings/model");
            this.fillSettings(settings);
            this.openModalElement(this.el["settings-modal"]);
        } catch (error) {
            this.showAlert(`读取设置失败：${error.message}`, "error");
        }
    }

    connectorTemplates() {
        return {
            github: {
                repo: "owner/repository",
                branch: "main",
                path: "docs",
                token: "",
                max_files: 50,
                extensions: [".md", ".txt", ".pdf", ".docx"],
                acl_template_id: "",
            },
            s3: {
                bucket: "knowledge-base",
                prefix: "policies/",
                endpoint_url: "",
                region: "us-east-1",
                access_key: "",
                secret_key: "",
                max_files: 100,
                acl_template_id: "",
            },
            feishu: {
                app_id: "cli_xxx",
                app_secret: "",
                space_id: "",
                max_documents: 100,
                acl_template_id: "",
            },
            confluence: {
                base_url: "https://example.atlassian.net/wiki",
                space: "DOCS",
                username: "",
                api_token: "",
                max_pages: 100,
                acl_template_id: "",
            },
        };
    }

    fillConnectorTemplate() {
        const kind = this.el["connector-kind"]?.value || "github";
        if (!this.el["connector-id"]?.value && !this.el["connector-config"]?.value.trim()) {
            this.el["connector-config"].value = JSON.stringify(this.connectorTemplates()[kind], null, 2);
        }
    }

    async openConnectors() {
        this.resetConnectorForm();
        this.openModalElement(this.el["connectors-modal"]);
        await this.loadConnectors();
    }

    resetConnectorForm() {
        this.el["connector-form"]?.reset();
        this.el["connector-id"].value = "";
        this.el["connector-kind"].disabled = false;
        this.el["connector-enabled"].checked = true;
        this.el["connector-kind"].value = "github";
        const select = this.el["connector-kb"];
        if (select) {
            select.innerHTML = this.knowledgeBases.map((kb) =>
                `<option value="${this.esc(kb.id)}" ${kb.id === this.currentKb?.id ? "selected" : ""}>${this.esc(kb.name)}</option>`
            ).join("");
        }
        this.el["connector-config"].value = JSON.stringify(this.connectorTemplates().github, null, 2);
        this.el["connector-form-result"].textContent = "";
    }

    async loadConnectors() {
        try {
            const data = await this.api("/connectors");
            this.connectors = data.connectors || [];
            this.renderConnectors();
        } catch (error) {
            this.el["connectors-list"].innerHTML = `<div class="citation-empty">${this.esc(error.message)}</div>`;
        }
    }

    async loadAclTemplates() {
        const select = this.el["upload-acl-template"];
        if (!select || !this.currentKb) return;
        try {
            const data = await this.api(`/acl/templates?kb_id=${encodeURIComponent(this.currentKb.id)}`);
            this.aclTemplates = data.templates || [];
            select.innerHTML = '<option value="">使用文档元数据 / 系统默认 ACL</option>' + this.aclTemplates.map((item) =>
                `<option value="${this.esc(item.id)}">${this.esc(item.name)} · ${this.esc(item.acl)}</option>`
            ).join("");
        } catch {
            this.aclTemplates = [];
            select.innerHTML = '<option value="">ACL 模板暂不可用</option>';
        }
    }

    renderConnectors() {
        const list = this.el["connectors-list"];
        if (!this.connectors.length) {
            list.innerHTML = '<div class="citation-empty">还没有连接器。右侧配置 GitHub、S3、飞书或 Confluence。</div>';
            return;
        }
        list.innerHTML = this.connectors.map((item) => {
            const status = item.sync_status === "failed" ? "失败" : item.sync_status === "syncing" ? "同步中" : "就绪";
            const kb = this.knowledgeBases.find((row) => row.id === item.kb_id);
            return `<article class="connector-card" data-connector-id="${this.esc(item.id)}">
                <div class="connector-card-head"><h3>${this.esc(item.name)}</h3><span class="score">${this.esc(status)}</span></div>
                <p>${this.esc(item.kind)} · ${this.esc(kb?.name || item.kb_id)} · ${this.esc(item.last_synced_at || "尚未同步")}</p>
                <p class="settings-hint">Webhook：${this.esc(item.webhook_url || "未配置")} · 已接收 ${Number(item.webhook_received_count || 0)} 次</p>
                ${item.last_error ? `<p class="evidence-warning">${this.esc(item.last_error)}</p>` : ""}
                <div class="connector-card-actions">
                    <button class="btn btn-primary btn-sm" type="button" data-connector-sync>同步</button>
                    <button class="btn btn-ghost btn-sm" type="button" data-connector-edit>编辑</button>
                    <button class="btn btn-ghost btn-sm" type="button" data-connector-webhook>轮换 Webhook 密钥</button>
                    <button class="btn btn-ghost btn-sm" type="button" data-connector-delete>删除</button>
                </div>
            </article>`;
        }).join("");
        list.querySelectorAll("[data-connector-id]").forEach((card) => {
            const id = card.dataset.connectorId;
            card.querySelector("[data-connector-sync]")?.addEventListener("click", () => this.syncConnector(id));
            card.querySelector("[data-connector-edit]")?.addEventListener("click", () => this.editConnector(id));
            card.querySelector("[data-connector-webhook]")?.addEventListener("click", () => this.rotateConnectorWebhook(id));
            card.querySelector("[data-connector-delete]")?.addEventListener("click", () => this.deleteConnector(id));
        });
    }

    editConnector(id) {
        const item = this.connectors.find((connector) => connector.id === id);
        if (!item) return;
        this.el["connector-id"].value = item.id;
        this.el["connector-name"].value = item.name;
        this.el["connector-kind"].value = item.kind;
        this.el["connector-kind"].disabled = true;
        this.el["connector-kb"].value = item.kb_id;
        this.el["connector-enabled"].checked = !!item.enabled;
        this.el["connector-config"].value = JSON.stringify(item.config || {}, null, 2);
        this.el["connector-form-result"].textContent = "敏感字段显示为 *** 时保留原值。";
    }

    async saveConnector() {
        const result = this.el["connector-form-result"];
        let config;
        try {
            config = JSON.parse(this.el["connector-config"].value || "{}");
        } catch (error) {
            result.textContent = `JSON 配置无效：${error.message}`;
            return;
        }
        const id = this.el["connector-id"].value;
        const body = {
            name: this.el["connector-name"].value.trim(),
            config,
            enabled: this.el["connector-enabled"].checked,
        };
        if (!id) {
            body.kind = this.el["connector-kind"].value;
            body.kb_id = this.el["connector-kb"].value;
        }
        this.el["connector-save"].disabled = true;
        result.textContent = "正在保存";
        try {
            const saved = await this.api(id ? `/connectors/${encodeURIComponent(id)}` : "/connectors", {
                method: id ? "PATCH" : "POST",
                body,
            });
            result.textContent = saved.webhook_secret
                ? `已保存。Webhook 地址：${new URL(saved.webhook_url, window.location.origin).href}；密钥（仅显示一次）：${saved.webhook_secret}`
                : "已保存";
            this.el["connector-kind"].disabled = false;
            await this.loadConnectors();
            if (!id) this.resetConnectorForm();
        } catch (error) {
            result.textContent = `保存失败：${error.message}`;
        } finally {
            this.el["connector-save"].disabled = false;
        }
    }

    async rotateConnectorWebhook(id) {
        if (!confirm("轮换后旧 Webhook 密钥立即失效，继续？")) return;
        try {
            const data = await this.api(`/connectors/${encodeURIComponent(id)}/webhook/rotate`, { method: "POST" });
            const url = new URL(data.webhook_url, window.location.origin).href;
            this.el["connector-form-result"].textContent = `新地址：${url}；新密钥（仅显示一次）：${data.webhook_secret}`;
            await this.loadConnectors();
        } catch (error) {
            this.el["connector-form-result"].textContent = `轮换失败：${error.message}`;
        }
    }

    async syncConnector(id) {
        const result = this.el["connector-form-result"];
        result.textContent = "正在增量同步，首次同步可能需要较长时间";
        try {
            const data = await this.api(`/connectors/${encodeURIComponent(id)}/sync`, {
                method: "POST",
                body: { force: false },
            });
            result.textContent = `同步完成：变更 ${data.changed}，新增分块 ${data.inserted}，删除来源 ${data.deleted_sources}`;
            await this.loadConnectors();
        } catch (error) {
            result.textContent = `同步失败：${error.message}`;
        }
    }

    async deleteConnector(id) {
        if (!confirm("删除连接器配置？已入库的文档会保留。")) return;
        try {
            await this.api(`/connectors/${encodeURIComponent(id)}`, { method: "DELETE" });
            await this.loadConnectors();
        } catch (error) {
            this.showAlert(`删除失败：${error.message}`, "error");
        }
    }

    fillSettings(settings) {
        ["llm", "emb"].forEach((kind) => {
            const section = (kind === "llm" ? settings.llm : settings.embedding) || {};
            const backend = section.backend || (kind === "llm" ? "extractive" : "onnx");
            const select = document.getElementById(`${kind}-backend`);
            if (select) select.value = backend;
            const config = section[backend] || {};
            this.setField(`${kind}-base-url`, config.base_url || "");
            this.setField(`${kind}-model`, config.model || "");
            this.setField(`${kind}-api-key`, "");
            const key = document.getElementById(`${kind}-api-key`);
            if (key) key.placeholder = config.api_key ? "已保存，留空不修改" : "可选";
            this.syncRemoteFields(kind);
        });
        const vision = settings.vision || {};
        if (this.el["vision-enabled"]) this.el["vision-enabled"].checked = Boolean(vision.enabled);
        this.setField("vision-base-url", vision.base_url || "");
        this.setField("vision-model", vision.model || "");
        this.setField("vision-api-key", "");
        const visionKey = this.el["vision-api-key"];
        if (visionKey) visionKey.placeholder = vision.api_key ? "已保存，留空不修改" : "可选";
        this.syncVisionFields();
    }

    syncVisionFields() {
        if (this.el["vision-fields"]) this.el["vision-fields"].hidden = !this.el["vision-enabled"]?.checked;
    }

    collectVision() {
        const vision = { enabled: Boolean(this.el["vision-enabled"]?.checked) };
        const baseUrl = this.el["vision-base-url"]?.value.trim() || "";
        const model = this.el["vision-model"]?.value.trim() || "";
        const apiKey = this.el["vision-api-key"]?.value.trim() || "";
        if (baseUrl) vision.base_url = baseUrl;
        if (model) vision.model = model;
        if (apiKey) vision.api_key = apiKey;
        return vision;
    }

    setField(id, value) {
        const element = document.getElementById(id);
        if (element) element.value = value;
    }

    syncRemoteFields(kind) {
        const backend = document.getElementById(`${kind}-backend`)?.value || (kind === "llm" ? "extractive" : "onnx");
        const container = document.getElementById(`${kind}-remote`);
        if (container) container.hidden = !["ollama", "openai"].includes(backend);
        if (kind === "llm") this.updateBackendNotice();
        const base = document.getElementById(`${kind}-base-url`);
        const model = document.getElementById(`${kind}-model`);
        if (backend === "ollama") {
            if (base && !base.value) base.value = "http://localhost:11434/v1";
            if (model && !model.value) model.placeholder = kind === "llm" ? "qwen3:4b-instruct-2507-q4_K_M" : "nomic-embed-text";
        } else if (backend === "openai") {
            if (base && (!base.value || base.value.includes("localhost"))) base.value = "https://api.deepseek.com/v1";
            if (model && !model.value) model.placeholder = kind === "llm" ? "deepseek-chat" : "text-embedding-3-small";
        }
    }

    collectKind(kind) {
        const backend = document.getElementById(`${kind}-backend`)?.value || (kind === "llm" ? "extractive" : "onnx");
        const result = { backend };
        if (["ollama", "openai"].includes(backend)) {
            const config = {
                base_url: document.getElementById(`${kind}-base-url`)?.value.trim() || "",
                model: document.getElementById(`${kind}-model`)?.value.trim() || "",
            };
            const apiKey = document.getElementById(`${kind}-api-key`)?.value.trim() || "";
            if (apiKey) config.api_key = apiKey;
            result[backend] = config;
        }
        return result;
    }

    async testModel(kind) {
        const config = this.collectKind(kind);
        const backend = config.backend;
        this.setSettingsResult("测试中");
        try {
            const result = await this.api("/settings/model/test", {
                method: "POST",
                body: {
                    kind: kind === "llm" ? "llm" : "embedding",
                    backend,
                    ...(config[backend] || {}),
                },
            });
            this.setSettingsResult(result.detail, result.ok ? "ok" : "err");
        } catch (error) {
            this.setSettingsResult(error.message, "err");
        }
    }

    async fetchModels(kind) {
        const backend = document.getElementById(kind + "-backend")?.value || "openai";
        const baseUrl = document.getElementById(kind + "-base-url")?.value.trim() || "";
        const apiKey = document.getElementById(kind + "-api-key")?.value.trim() || "";
        if (!baseUrl) {
            this.setSettingsResult("请先填写服务地址", "err");
            return;
        }
        this.setSettingsResult("正在拉取模型…");
        try {
            const result = await this.api("/settings/models", {
                method: "POST",
                body: {
                    kind: kind === "llm" ? "llm" : "embedding",
                    backend,
                    base_url: baseUrl,
                    api_key: apiKey,
                },
            });
            if (!result.ok) {
                this.setSettingsResult(result.detail || "拉取失败", "err");
                return;
            }
            const datalist = document.getElementById(kind + "-model-list");
            if (datalist) {
                datalist.innerHTML = (result.models || []).map((m) => {
                    const id = m.id || "";
                    const name = m.name || id;
                    return '<option value="' + this.esc(id) + '">' + this.esc(name) + "</option>";
                }).join("");
            }
            this.setSettingsResult("已拉取 " + result.count + " 个模型，可下拉选择", "ok");
        } catch (error) {
            this.setSettingsResult(error.message, "err");
        }
    }

    async saveSettings() {
        const button = this.el["settings-save"];
        button.disabled = true;
        this.setSettingsResult("保存中");
        try {
            const result = await this.api("/settings/model", {
                method: "PUT",
                body: { llm: this.collectKind("llm"), embedding: this.collectKind("emb"), vision: this.collectVision() },
            });
            this.setSettingsResult(result.warnings?.join(" ") || "已保存", "ok");
            await this.loadKnowledgeBases();
        } catch (error) {
            this.setSettingsResult(error.message, "err");
        } finally {
            button.disabled = false;
        }
    }

    async resetSettings() {
        if (!confirm("恢复配置文件中的模型设置？")) return;
        try {
            const result = await this.api("/settings/model", { method: "DELETE" });
            this.fillSettings(result);
            this.setSettingsResult("已恢复", "ok");
            await this.loadKnowledgeBases();
        } catch (error) {
            this.setSettingsResult(error.message, "err");
        }
    }

    setSettingsResult(text, kind = "") {
        if (!this.el["settings-result"]) return;
        this.el["settings-result"].textContent = text;
        this.el["settings-result"].className = `settings-result${kind ? ` settings-${kind}` : ""}`;
    }

    async openTasks() {
        this.openModalElement(this.el["tasks-modal"]);
        await this.loadIngestJobs();
    }

    async loadIngestJobs() {
        clearTimeout(this.tasksTimer);
        try {
            const data = await this.api("/ingest/jobs?limit=50");
            this.ingestJobs = data.jobs || [];
            this.renderIngestJobs();
            const busy = this.ingestJobs.some((job) => ["queued", "running"].includes(job.status));
            if (busy && this.el["tasks-modal"].classList.contains("active")) {
                this.tasksTimer = setTimeout(() => this.loadIngestJobs(), 1800);
            }
        } catch (error) {
            this.el["tasks-content"].innerHTML = `<div class="command-empty">${this.esc(error.message)}</div>`;
        }
    }

    renderIngestJobs() {
        const box = this.el["tasks-content"];
        if (!this.ingestJobs.length) {
            box.innerHTML = '<div class="command-empty">暂无任务</div>';
            return;
        }
        const labels = {
            queued: "排队", running: "处理中", done: "成功",
            failed: "失败", interrupted: "已中断",
        };
        box.innerHTML = this.ingestJobs.map((job, index) => {
            const status = labels[job.status] || job.status;
            const canRetry = ["failed", "interrupted"].includes(job.status) && ["file", "url", "dir"].includes(job.kind);
            const result = job.status === "done" && job.result
                ? this.ingestResultText(job.result)
                : "";
            const detail = job.error || result;
            return `<article class="task-row" data-task="${index}">
                <span class="task-state task-${this.esc(job.status)}"><span class="task-status"></span>${this.esc(status)}</span>
                <div class="task-main">
                    <div class="task-title">${this.esc(job.label || job.kind)}</div>
                    ${detail ? `<div class="task-detail">${this.esc(detail)}</div>` : ""}
                </div>
                <span class="task-time">${this.esc(this.jobTime(job.created_at))}</span>
                ${canRetry ? `<button class="btn btn-ghost btn-sm task-retry" type="button" data-retry="${index}">${job.kind === "file" ? "重新上传" : "重新导入"}</button>` : ""}
            </article>`;
        }).join("");
        box.querySelectorAll("[data-retry]").forEach((button) => {
            button.addEventListener("click", () => this.retryIngestJob(this.ingestJobs[Number(button.dataset.retry)]));
        });
    }

    jobTime(value) {
        const date = new Date(Number(value || 0) * 1000);
        if (Number.isNaN(date.getTime())) return "";
        return new Intl.DateTimeFormat("zh-CN", {
            month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false,
        }).format(date);
    }

    async retryIngestJob(job) {
        if (!job) return;
        if (job.kind === "file") {
            this.closeAllModals();
            this.el["file-input"].click();
            return;
        }
        const kbId = job.meta?.kb_id || this.currentKb?.id;
        if (job.kind === "url") {
            const url = job.meta?.url || job.label;
            this.closeAllModals();
            await this.importUrl(url, kbId);
            return;
        }
        if (job.kind === "dir") {
            const directory = job.meta?.dir || job.label;
            if (!directory || !kbId) return;
            this.closeAllModals();
            try {
                let result = await this.api("/ingest/dir", {
                    method: "POST",
                    body: { dir_path: directory, kb_id: kbId, background: true },
                });
                if (result.job_id) result = await this.waitForIngestJob(result.job_id, directory);
                this.showAlert(`已导入 ${Number(result.docs || 0)} 篇`);
                await this.loadKnowledgeBases();
            } catch (error) {
                this.showAlert(`导入失败：${error.message}`, "error");
            }
        }
    }

    async openDocs() {
        this.el["docs-kb-name"].textContent = this.currentKb?.name || "全部知识库";
        this.el["docs-filter"].value = "";
        this.el["docs-source-filter"].value = "";
        this.el["docs-back"].hidden = true;
        this.el["docs-filter"].hidden = false;
        this.openModalElement(this.el["docs-modal"]);
        await this.loadDocs();
    }

    async loadDocs() {
        const box = this.el["docs-content"];
        box.innerHTML = '<div class="command-empty">加载中</div>';
        try {
            const params = new URLSearchParams({ sort: "recent" });
            if (this.currentKb?.id) params.set("kb_id", this.currentKb.id);
            const data = await this.api(`/documents?${params}`);
            this.documents = data.documents || [];
            this.el["docs-back"].hidden = true;
            this.el["docs-filter"].hidden = false;
            this.renderDocs(this.documents);
        } catch (error) {
            box.innerHTML = `<div class="command-empty">${this.esc(error.message)}</div>`;
        }
    }

    renderDocs(documents) {
        const box = this.el["docs-content"];
        const keyword = this.el["docs-filter"].value.trim().toLowerCase();
        const sourceType = this.el["docs-source-filter"].value;
        const list = documents.filter((document) => {
            if (this.currentKb?.id && document.kb_id !== this.currentKb.id) return false;
            if (sourceType && document.source_type !== sourceType) return false;
            const text = `${document.title || ""} ${document.source || ""}`.toLowerCase();
            return !keyword || text.includes(keyword);
        });
        if (!list.length) {
            box.innerHTML = '<div class="command-empty">没有资料</div>';
            return;
        }
        box.innerHTML = `<ul class="docs-list">${list.map((document) => `
            <li class="docs-record">
                <button class="docs-item" type="button" data-doc-open="${this.esc(document.id)}">
                    <span class="item-main">${this.esc(document.title || document.source)}</span>
                    <span class="item-meta">${Number(document.chunks || 0)} 分块 · ${this.esc(document.doc_status || "active")} · ${this.esc(document.index_status || "indexed")}${document.governance_reminders ? ` · ${document.governance_reminders} 条治理提醒` : ""}${document.responsible_name ? ` · 负责人 ${this.esc(document.responsible_name)}` : ""}</span>
                </button>
                ${this.documentActionsMarkup(document)}
            </li>
        `).join("")}</ul>`;
        box.querySelectorAll("[data-doc-open]").forEach((item) => {
            item.addEventListener("click", () => {
                const document = this.documents.find((entry) => entry.id === item.dataset.docOpen);
                if (document) this.openDocChunks(document.source, document);
            });
        });
        box.querySelectorAll(".docs-record").forEach((row) => {
            const document = this.documents.find((entry) => entry.id === row.querySelector("[data-doc-open]")?.dataset.docOpen);
            if (document) this.bindDocumentActions(row, document);
        });
    }

    documentActionsMarkup(document) {
        const locked = document.access_role === "viewer";
        const status = document.doc_status || "active";
        const indexStatus = document.index_status || "indexed";
        const indexClass = indexStatus === "failed" ? "bad" : indexStatus === "indexed" ? "ok" : "warn";
        return `<div class="docs-row-actions">
            <span class="status-pill ${indexClass}" title="${this.esc(document.last_index_error || "")}">${this.esc(indexStatus)}</span>
            <select class="form-control docs-status-select" data-doc-status="${this.esc(document.id)}" aria-label="资料状态" ${locked ? "disabled" : ""}>
                <option value="active" ${status === "active" ? "selected" : ""}>生效</option>
                <option value="draft" ${status === "draft" ? "selected" : ""}>草稿</option>
                <option value="expired" ${status === "expired" ? "selected" : ""}>失效</option>
            </select>
            <button class="btn btn-ghost btn-sm" type="button" data-doc-reindex="${this.esc(document.id)}" ${locked || document.source_type === "web" ? "disabled" : ""}>重索引</button>
            <button class="btn btn-ghost btn-sm" type="button" data-doc-tables="${this.esc(document.id)}">表格</button>
            <button class="btn btn-ghost btn-sm" type="button" data-doc-versions="${this.esc(document.id)}">版本</button>
            <button class="btn btn-ghost btn-sm docs-delete" type="button" data-doc-delete="${this.esc(document.id)}" ${locked ? "disabled" : ""}>删除</button>
        </div>`;
    }

    bindDocumentActions(root, document) {
        root.querySelector(`[data-doc-status="${CSS.escape(document.id)}"]`)?.addEventListener("change", (event) => {
            this.updateDocumentStatus(document, event.target.value, event.target);
        });
        root.querySelector(`[data-doc-reindex="${CSS.escape(document.id)}"]`)?.addEventListener("click", (event) => {
            this.reindexDocument(document, event.currentTarget);
        });
        root.querySelector(`[data-doc-delete="${CSS.escape(document.id)}"]`)?.addEventListener("click", () => {
            this.deleteDocument(document);
        });
        root.querySelector(`[data-doc-tables="${CSS.escape(document.id)}"]`)?.addEventListener("click", () => {
            this.openDocumentTables(document);
        });
        root.querySelector(`[data-doc-versions="${CSS.escape(document.id)}"]`)?.addEventListener("click", () => {
            this.openDocumentVersions(document);
        });
    }

    async updateDocumentStatus(document, status, select) {
        select.disabled = true;
        try {
            await this.api(`/documents/${encodeURIComponent(document.id)}/status`, {
                method: "PATCH",
                body: { status },
            });
            document.doc_status = status;
            this.showAlert(`资料状态已改为 ${status}`);
            if (this.el["docs-modal"].classList.contains("active")) await this.loadDocs();
        } catch (error) {
            select.value = document.doc_status || "active";
            this.showAlert(`状态修改失败：${error.message}`, "error");
        } finally {
            select.disabled = false;
        }
    }

    async reindexDocument(document, button) {
        button.disabled = true;
        const label = button.textContent;
        button.textContent = "索引中";
        try {
            const result = await this.api(`/documents/${encodeURIComponent(document.id)}/reindex`, { method: "POST" });
            this.showAlert(`重新索引完成 · ${result.ingested || result.chunks || 0} 个分块`);
            await this.loadDocs();
            await this.loadKnowledgeBases();
        } catch (error) {
            this.showAlert(`重索引失败：${error.message}`, "error");
            if (this.el["docs-modal"].classList.contains("active")) await this.loadDocs();
        } finally {
            button.disabled = false;
            button.textContent = label;
        }
    }

    async deleteDocument(document) {
        if (!confirm(`删除“${document.title || document.source}”的索引记录？`)) return;
        const purgeRaw = document.source_type !== "web"
            && confirm("是否同时删除本地原始文件？选择取消将保留原文件，之后可重新上传。");
        try {
            const params = new URLSearchParams({ purge_raw: String(purgeRaw) });
            await this.api(`/documents/${encodeURIComponent(document.id)}?${params}`, { method: "DELETE" });
            this.showAlert(`已删除 ${document.title || document.source}`);
            await this.loadDocs();
            await this.loadKnowledgeBases();
        } catch (error) {
            this.showAlert(`删除失败：${error.message}`, "error");
        }
    }

    async refreshGovernanceBadge() {
        try {
            const data = await this.api("/governance/overview");
            const count = Number(data.assigned_to_me || 0);
            if (this.el["governance-badge"]) {
                this.el["governance-badge"].hidden = !count;
                this.el["governance-badge"].textContent = count > 99 ? "99+" : String(count);
            }
        } catch {
            if (this.el["governance-badge"]) this.el["governance-badge"].hidden = true;
        }
    }

    async openGovernance() {
        this.openModalElement(this.el["governance-modal"]);
        this.el["governance-content"].innerHTML = '<div class="command-empty">加载中</div>';
        try {
            const params = new URLSearchParams({ include_acknowledged: "false" });
            if (this.currentKb?.id) params.set("kb_id", this.currentKb.id);
            const data = await this.api(`/governance/reminders?${params}`);
            this.governanceReminders = data.reminders || [];
            this.renderGovernanceList(data);
        } catch (error) {
            this.el["governance-content"].innerHTML = `<div class="command-empty">${this.esc(error.message)}</div>`;
        }
    }

    renderGovernanceList(data) {
        const summary = data.summary || {};
        const byKind = summary.by_kind || {};
        const reminders = this.governanceReminders;
        this.el["governance-subtitle"].textContent = this.currentKb?.name
            ? `${this.currentKb.name} · 即将过期、逾期复核与索引失败`
            : "全部可访问知识库 · 即将过期、逾期复核与索引失败";
        const list = reminders.length ? reminders.map((item) => `
            <article class="reminder-row">
                <div>
                    <strong>${this.esc(item.document_title || item.source || "资料")}</strong>
                    <div class="reminder-meta">
                        <span class="status-chip ${item.kind === "index_failed" || item.kind === "expired" ? "rejected" : "pending_review"}">${this.esc(item.label || item.kind)}</span>
                        <span>${this.esc(item.kb_name || "知识库")}</span>
                        ${item.due_at ? `<span>截止 ${this.esc(this.formatTime(item.due_at))}</span>` : ""}
                    </div>
                    <p class="settings-hint">${this.esc(item.message || "")}</p>
                </div>
                <div class="docs-row-actions">
                    <button class="btn btn-secondary btn-sm" type="button" data-governance-doc="${this.esc(item.document_id)}">设置责任人</button>
                    <button class="btn btn-ghost btn-sm" type="button" data-reminder-ack="${this.esc(item.id)}">确认收到</button>
                </div>
            </article>
        `).join("") : '<div class="command-empty">当前没有待处理提醒</div>';
        this.el["governance-content"].innerHTML = `
            <div class="governance-summary">
                ${this.governanceMetric("待处理", summary.total || 0)}
                ${this.governanceMetric("即将过期", byKind.expiring || 0)}
                ${this.governanceMetric("逾期复核", byKind.overdue_review || 0)}
                ${this.governanceMetric("索引失败", byKind.index_failed || 0)}
            </div>
            <div class="reminder-list">${list}</div>`;
        this.el["governance-content"].querySelectorAll("[data-governance-doc]").forEach((button) => {
            button.addEventListener("click", () => this.openGovernanceDocument(button.dataset.governanceDoc));
        });
        this.el["governance-content"].querySelectorAll("[data-reminder-ack]").forEach((button) => {
            button.addEventListener("click", () => this.acknowledgeReminder(button.dataset.reminderAck, button));
        });
    }

    governanceMetric(label, value) {
        return `<div class="governance-metric"><strong>${Number(value || 0)}</strong><span>${this.esc(label)}</span></div>`;
    }

    async openGovernanceDocument(recordId) {
        this.el["governance-content"].innerHTML = '<div class="command-empty">加载中</div>';
        try {
            const data = await this.api(`/governance/documents/${encodeURIComponent(recordId)}`);
            this.governanceDetail = data;
            this.renderGovernanceDetail(data);
        } catch (error) {
            this.el["governance-content"].innerHTML = `<div class="command-empty">${this.esc(error.message)}</div>`;
        }
    }

    renderGovernanceDetail(data) {
        const document = data.document || {};
        const users = data.available_users || [];
        const ownerOptions = users.map((user) => `<option value="${this.esc(user.id)}" ${document.responsible_user_id === user.id ? "selected" : ""}>${this.esc(user.username)}${user.department ? ` · ${this.esc(user.department)}` : ""}</option>`).join("");
        const reminders = data.reminders || [];
        this.el["governance-subtitle"].textContent = `${document.title || document.source} · ${document.kb_name || "知识库"}`;
        this.el["governance-content"].innerHTML = `
            <div class="version-toolbar">
                <button class="btn btn-ghost btn-sm" id="governance-back" type="button">返回提醒</button>
                <span class="status-chip ${document.doc_status === "active" ? "published" : "pending_review"}">${this.esc(document.doc_status || "active")}</span>
                <span class="status-chip">${this.esc(document.index_status || "indexed")}</span>
            </div>
            <form id="governance-form" class="governance-form">
                <label class="form-span">负责人账号
                    <select id="governance-owner" class="form-control"><option value="">未绑定账号</option>${ownerOptions}</select>
                </label>
                <label>外部/展示名称
                    <input id="governance-owner-name" class="form-control" maxlength="128" value="${this.esc(document.responsible_name || "")}" placeholder="如：法务部 王老师">
                </label>
                <label>复核周期（天）
                    <input id="governance-interval" class="form-control" type="number" min="1" max="3650" value="${Number(document.review_interval_days || 90)}">
                </label>
                <label>生效日期
                    <input id="governance-effective" class="form-control" type="date" value="${this.esc(this.dateInputValue(document.effective_at))}">
                </label>
                <label>失效日期
                    <input id="governance-valid-until" class="form-control" type="date" value="${this.esc(this.dateInputValue(document.valid_until))}">
                </label>
                <p class="settings-hint form-span">上次复核：${this.esc(this.formatTime(document.last_reviewed_at))}。保存失效日期后，系统会自动提醒，并在到期时停止线上检索。</p>
                <div class="form-actions form-span">
                    <button id="governance-review" class="btn btn-secondary" type="button">标记已复核</button>
                    <button class="btn btn-primary" type="submit">保存治理设置</button>
                </div>
            </form>
            <div class="reminder-list">${reminders.length ? reminders.map((item) => `
                <article class="reminder-row"><div><strong>${this.esc(item.label)}</strong><p class="settings-hint">${this.esc(item.message)}</p></div><button class="btn btn-ghost btn-sm" type="button" data-reminder-ack="${this.esc(item.id)}">确认收到</button></article>
            `).join("") : '<div class="command-empty">暂无治理提醒</div>'}</div>`;
        this.el["governance-content"].querySelector("#governance-back")?.addEventListener("click", () => this.openGovernance());
        this.el["governance-content"].querySelector("#governance-form")?.addEventListener("submit", (event) => {
            event.preventDefault();
            this.saveGovernance(document.id);
        });
        this.el["governance-content"].querySelector("#governance-review")?.addEventListener("click", () => this.reviewGovernanceDocument(document.id));
        this.el["governance-content"].querySelectorAll("[data-reminder-ack]").forEach((button) => {
            button.addEventListener("click", () => this.acknowledgeReminder(button.dataset.reminderAck, button));
        });
    }

    dateInputValue(value) {
        if (!value) return "";
        const text = String(value);
        return text.includes("T") ? text.slice(0, 10) : text.slice(0, 10);
    }

    async saveGovernance(recordId) {
        const body = {
            responsible_user_id: this.el["governance-content"].querySelector("#governance-owner").value || null,
            responsible_name: this.el["governance-content"].querySelector("#governance-owner-name").value.trim() || null,
            review_interval_days: Number(this.el["governance-content"].querySelector("#governance-interval").value || 90),
            effective_at: this.el["governance-content"].querySelector("#governance-effective").value || null,
            valid_until: this.el["governance-content"].querySelector("#governance-valid-until").value || null,
        };
        try {
            await this.api(`/documents/${encodeURIComponent(recordId)}/governance`, { method: "PATCH", body });
            this.showAlert("治理设置已保存");
            await this.openGovernanceDocument(recordId);
            await this.refreshGovernanceBadge();
            if (this.el["docs-modal"].classList.contains("active")) await this.loadDocs();
        } catch (error) {
            this.showAlert(`保存失败：${error.message}`, "error");
        }
    }

    async reviewGovernanceDocument(recordId) {
        const container = this.el["governance-content"];
        const body = {
            review_interval_days: Number(container.querySelector("#governance-interval")?.value || 90),
            effective_at: container.querySelector("#governance-effective")?.value || null,
            valid_until: container.querySelector("#governance-valid-until")?.value || null,
        };
        try {
            await this.api(`/documents/${encodeURIComponent(recordId)}/review`, { method: "POST", body });
            this.showAlert("已记录本次复核");
            await this.openGovernanceDocument(recordId);
            await this.refreshGovernanceBadge();
        } catch (error) {
            this.showAlert(`复核失败：${error.message}`, "error");
        }
    }

    async acknowledgeReminder(reminderId, button) {
        if (button) button.disabled = true;
        try {
            await this.api(`/governance/reminders/${encodeURIComponent(reminderId)}/acknowledge`, { method: "POST" });
            await this.openGovernance();
            await this.refreshGovernanceBadge();
        } catch (error) {
            this.showAlert(`操作失败：${error.message}`, "error");
        } finally {
            if (button) button.disabled = false;
        }
    }

    async openVersions() {
        this.openModalElement(this.el["versions-modal"]);
        this.el["versions-content"].innerHTML = '<div class="command-empty">加载中</div>';
        this.currentVersionDocument = null;
        this.el["versions-subtitle"].textContent = this.currentKb?.name || "全部可访问知识库";
        try {
            const params = new URLSearchParams();
            if (this.currentKb?.id) params.set("kb_id", this.currentKb.id);
            const data = await this.api(`/versions?${params}`);
            this.versionDocuments = data.documents || [];
            this.renderVersionDocumentList();
        } catch (error) {
            this.el["versions-content"].innerHTML = `<div class="command-empty">${this.esc(error.message)}</div>`;
        }
    }

    renderVersionDocumentList() {
        if (!this.versionDocuments.length) {
            this.el["versions-content"].innerHTML = '<div class="command-empty">还没有版本记录。重新上传文档或修改内容后，系统会自动保存版本。</div>';
            return;
        }
        this.el["versions-subtitle"].textContent = this.currentKb?.name || "全部可访问知识库";
        this.el["versions-content"].innerHTML = `<div class="version-document-list">${this.versionDocuments.map((document) => `
            <button class="version-document" type="button" data-version-doc="${this.esc(document.id)}">
                <div><strong>${this.esc(document.title || document.source)}</strong><div class="version-meta"><span>${this.esc(document.kb_name || "知识库")}</span><span>共 ${Number(document.version_count || 0)} 个版本</span><span>最新 v${Number(document.latest_version_no || 0)}</span>${document.pending_reviews ? `<span class="status-chip pending_review">${document.pending_reviews} 个待审核</span>` : ""}</div></div>
                <span>查看</span>
            </button>`).join("")}</div>`;
        this.el["versions-content"].querySelectorAll("[data-version-doc]").forEach((button) => {
            button.addEventListener("click", () => {
                const document = this.versionDocuments.find((item) => item.id === button.dataset.versionDoc);
                if (document) this.openDocumentVersions(document);
            });
        });
    }

    async openDocumentVersions(document) {
        if (!this.el["versions-modal"].classList.contains("active")) this.openModalElement(this.el["versions-modal"]);
        this.currentVersionDocument = document;
        this.el["versions-content"].innerHTML = '<div class="command-empty">加载中</div>';
        try {
            const data = await this.api(`/documents/${encodeURIComponent(document.id)}/versions`);
            this.currentVersions = data.versions || [];
            this.renderVersionHistory(data);
        } catch (error) {
            this.el["versions-content"].innerHTML = `<div class="command-empty">${this.esc(error.message)}</div>`;
        }
    }

    renderVersionHistory(data) {
        const document = this.currentVersionDocument || {};
        const versions = this.currentVersions;
        this.el["versions-subtitle"].textContent = `${document.title || document.source || data.source} · ${document.kb_name || "知识库"}`;
        if (!versions.length) {
            this.el["versions-content"].innerHTML = '<button id="versions-back" class="btn btn-ghost btn-sm" type="button">返回文档列表</button><div class="command-empty">暂无版本记录</div>';
            this.el["versions-content"].querySelector("#versions-back")?.addEventListener("click", () => this.renderVersionDocumentList());
            return;
        }
        const options = versions.map((version) => `<option value="${this.esc(version.id)}">${this.esc(version.version)} · ${this.esc(version.change_note || "内容更新")}</option>`).join("");
        const rows = versions.map((version) => {
            const summary = version.summary || {};
            const current = version.id === data.current_version_id;
            return `<article class="version-row">
                <div>
                    <strong>${this.esc(version.version)} ${current ? '<span class="status-chip published">当前</span>' : ""}</strong>
                    <div class="version-meta"><span class="status-chip ${this.esc(version.status)}">${this.versionStatusLabel(version.status)}</span><span class="risk-chip ${this.esc(summary.risk || "low")}">${this.riskLabel(summary.risk)}</span><span>${this.esc(this.formatTime(version.created_at))}</span><span>+${Number(summary.added || 0)} / -${Number(summary.removed || 0)} / ~${Number(summary.modified || 0)}</span></div>
                    <p class="settings-hint">${this.esc(version.change_note || "未填写变更说明")}</p>
                </div>
                <div class="docs-row-actions">
                    ${version.status === "pending_review" ? `<button class="btn btn-primary btn-sm" type="button" data-version-publish="${this.esc(version.id)}">审核发布</button><button class="btn btn-ghost btn-sm" type="button" data-version-reject="${this.esc(version.id)}">拒绝</button>` : ""}
                    ${!current && version.status !== "pending_review" ? `<button class="btn btn-secondary btn-sm" type="button" data-version-restore="${this.esc(version.id)}">恢复</button><button class="btn btn-ghost btn-sm" type="button" data-version-restore-review="${this.esc(version.id)}">提交恢复审核</button>` : ""}
                </div>
            </article>`;
        }).join("");
        this.el["versions-content"].innerHTML = `
            <div class="version-toolbar">
                <button id="versions-back" class="btn btn-ghost btn-sm" type="button">返回文档列表</button>
                <label><span class="form-label">对比起点</span><select id="version-from" class="form-control">${options}</select></label>
                <label><span class="form-label">对比终点</span><select id="version-to" class="form-control">${options}</select></label>
                <button id="version-diff" class="btn btn-secondary" type="button">查看分块差异</button>
            </div>
            <div class="version-history">${rows}</div>
            <div id="version-diff-result"></div>`;
        const fromSelect = this.el["versions-content"].querySelector("#version-from");
        const toSelect = this.el["versions-content"].querySelector("#version-to");
        if (toSelect && versions.length > 1) toSelect.value = versions[1].id;
        this.el["versions-content"].querySelector("#versions-back")?.addEventListener("click", () => this.renderVersionDocumentList());
        this.el["versions-content"].querySelector("#version-diff")?.addEventListener("click", () => this.showVersionDiff(document.id, fromSelect.value, toSelect.value));
        this.el["versions-content"].querySelectorAll("[data-version-publish]").forEach((button) => button.addEventListener("click", () => this.publishVersion(document.id, button.dataset.versionPublish, button)));
        this.el["versions-content"].querySelectorAll("[data-version-reject]").forEach((button) => button.addEventListener("click", () => this.rejectVersion(document.id, button.dataset.versionReject, button)));
        this.el["versions-content"].querySelectorAll("[data-version-restore]").forEach((button) => button.addEventListener("click", () => this.restoreVersion(document.id, button.dataset.versionRestore, false, button)));
        this.el["versions-content"].querySelectorAll("[data-version-restore-review]").forEach((button) => button.addEventListener("click", () => this.restoreVersion(document.id, button.dataset.versionRestoreReview, true, button)));
    }

    versionStatusLabel(status) {
        return { published: "已发布", pending_review: "待审核", rejected: "已拒绝" }[status] || status;
    }

    riskLabel(risk) {
        return { high: "重大变更", medium: "中等变更", low: "小变更" }[risk] || "变更";
    }

    async showVersionDiff(recordId, fromVersionId, toVersionId) {
        const resultBox = this.el["versions-content"].querySelector("#version-diff-result");
        if (!resultBox || fromVersionId === toVersionId) {
            this.showAlert("请选择两个不同版本", "error");
            return;
        }
        const params = new URLSearchParams({ from_version_id: fromVersionId, to_version_id: toVersionId });
        resultBox.innerHTML = '<div class="command-empty">计算差异中</div>';
        try {
            const data = await this.api(`/documents/${encodeURIComponent(recordId)}/versions/diff?${params}`);
            const summary = data.summary || {};
            resultBox.innerHTML = `
                <div class="governance-summary">${this.governanceMetric("新增", summary.added || 0)}${this.governanceMetric("删除", summary.removed || 0)}${this.governanceMetric("修改", summary.modified || 0)}${this.governanceMetric("变更比例", `${Math.round(Number(summary.changed_ratio || 0) * 100)}%`)}</div>
                <div class="diff-list">${(data.changes || []).map((change) => `<article class="diff-card ${this.esc(change.type)}"><strong>${this.esc({ added: "新增分块", removed: "删除分块", modified: "修改分块" }[change.type] || change.type)} · #${this.esc(change.chunk_index ?? "-")}</strong>\n${this.esc(change.from_text || change.to_text || "")}</article>`).join("") || '<div class="command-empty">两个版本内容一致</div>'}</div>`;
        } catch (error) {
            resultBox.innerHTML = `<div class="command-empty">${this.esc(error.message)}</div>`;
        }
    }

    async publishVersion(recordId, versionId, button) {
        if (!confirm("发布此版本？线上检索会立即切换到该版本。")) return;
        button.disabled = true;
        try {
            await this.api(`/documents/${encodeURIComponent(recordId)}/versions/${encodeURIComponent(versionId)}/publish`, { method: "POST", body: { change_note: "审核通过并发布" } });
            this.showAlert("版本已发布");
            await this.openDocumentVersions(this.currentVersionDocument);
            await this.loadKnowledgeBases();
        } catch (error) {
            this.showAlert(`发布失败：${error.message}`, "error");
        } finally {
            button.disabled = false;
        }
    }

    async rejectVersion(recordId, versionId, button) {
        if (!confirm("拒绝此待审核版本？")) return;
        button.disabled = true;
        try {
            await this.api(`/documents/${encodeURIComponent(recordId)}/versions/${encodeURIComponent(versionId)}/reject`, { method: "POST", body: { change_note: "审核未通过" } });
            await this.openDocumentVersions(this.currentVersionDocument);
        } catch (error) {
            this.showAlert(`操作失败：${error.message}`, "error");
        } finally {
            button.disabled = false;
        }
    }

    async restoreVersion(recordId, versionId, requireReview, button) {
        const prompt = requireReview ? "提交恢复审核？线上内容暂时不变。" : "立即恢复此版本？线上检索会切换到旧内容。";
        if (!confirm(prompt)) return;
        button.disabled = true;
        try {
            const result = await this.api(`/documents/${encodeURIComponent(recordId)}/versions/${encodeURIComponent(versionId)}/restore`, {
                method: "POST",
                body: { require_review: requireReview, change_note: requireReview ? `提交恢复自 ${versionId} 的审核` : `恢复历史版本 ${versionId}` },
            });
            this.showAlert(result.status === "pending_review" ? "恢复请求已提交审核" : "历史版本已恢复");
            await this.openDocumentVersions(this.currentVersionDocument);
            await this.loadKnowledgeBases();
        } catch (error) {
            this.showAlert(`恢复失败：${error.message}`, "error");
        } finally {
            button.disabled = false;
        }
    }

    async resolveDocumentRecord(source, kbId) {
        let document = this.documents.find((item) => item.source === source && (!kbId || item.kb_id === kbId));
        if (document) return document;
        const params = new URLSearchParams({ sort: "name" });
        if (kbId) params.set("kb_id", kbId);
        const data = await this.api(`/documents?${params}`);
        this.documents = data.documents || this.documents;
        return this.documents.find((item) => item.source === source && (!kbId || item.kb_id === kbId));
    }

    async openDocumentTables(document) {
        this.openModal("结构化表格", '<div class="command-empty">加载表格中</div>');
        try {
            const data = await this.api(`/documents/${encodeURIComponent(document.id)}/tables`);
            const tables = data.tables || [];
            if (!tables.length) {
                this.el["modal-body"].innerHTML = '<div class="command-empty">该文档没有可查询的结构化表格。Excel/CSV 重新入库后即可按列筛选与聚合。</div>';
                return;
            }
            this.el["modal-body"].innerHTML = `<div class="version-history">${tables.map((table) => `
                <button class="version-document" type="button" data-table-open="${this.esc(table.table_id)}"><div><strong>${this.esc(table.sheet || table.source)}</strong><div class="version-meta"><span>${Number(table.row_count || 0)} 行</span><span>${Number((table.headers || []).length)} 列</span><span>${this.esc((table.headers || []).slice(0, 5).join("、"))}</span></div></div><span>查询</span></button>`).join("")}</div>`;
            this.el["modal-body"].querySelectorAll("[data-table-open]").forEach((button) => {
                button.addEventListener("click", () => {
                    const table = tables.find((item) => item.table_id === button.dataset.tableOpen);
                    if (table) this.renderTableWorkbench(document, table);
                });
            });
        } catch (error) {
            this.el["modal-body"].innerHTML = `<div class="command-empty">${this.esc(error.message)}</div>`;
        }
    }

    async openTableQuery(source, tableId) {
        try {
            const kbId = source.kb_id || source.metadata?.kb_id || this.currentKb?.id;
            const document = await this.resolveDocumentRecord(source.source || source.metadata?.source, kbId);
            if (!document) throw new Error("找不到该表格所属文档");
            await this.openDocumentTables(document);
            const data = await this.api(`/documents/${encodeURIComponent(document.id)}/tables`);
            const table = (data.tables || []).find((item) => item.table_id === tableId);
            if (table) this.renderTableWorkbench(document, table);
        } catch (error) {
            this.showAlert(error.message, "error");
        }
    }

    renderTableWorkbench(document, table) {
        this.el["modal-title"].textContent = `${table.sheet || document.title || document.source} · 表格查询`;
        const columnOptions = (table.headers || []).map((header) => `<option value="${this.esc(header)}">${this.esc(header)}</option>`).join("");
        this.el["modal-body"].innerHTML = `<div class="table-query-panel">
            <form id="table-question-form" class="web-search-form"><input id="table-question" class="form-control" placeholder="用自然语言查询，例如：一线城市住宿标准平均是多少"><button class="btn btn-primary" type="submit">自然语言查询</button></form>
            <details class="settings-section"><summary>按列筛选与聚合</summary><form id="table-structured-form" class="governance-form">
                <label>筛选列<select id="table-filter-column" class="form-control">${columnOptions}</select></label>
                <label>条件<select id="table-filter-op" class="form-control"><option value="contains">包含</option><option value="eq">等于</option><option value="gt">大于</option><option value="gte">大于等于</option><option value="lt">小于</option><option value="lte">小于等于</option></select></label>
                <label>筛选值<input id="table-filter-value" class="form-control"></label>
                <label>分组列<select id="table-group-column" class="form-control"><option value="">不分组</option>${columnOptions}</select></label>
                <label>聚合<select id="table-metric-agg" class="form-control"><option value="">不聚合</option><option value="sum">求和</option><option value="avg">平均</option><option value="min">最小</option><option value="max">最大</option><option value="count">计数</option></select></label>
                <label>聚合列<select id="table-metric-column" class="form-control">${columnOptions}</select></label>
                <div class="form-actions form-span"><button class="btn btn-secondary" type="submit">执行筛选/聚合</button></div>
            </form></details>
            <div id="table-query-result" class="command-empty">可输入问题，或直接执行筛选/聚合。</div>
        </div>`;
        this.el["modal-body"].querySelector("#table-question-form")?.addEventListener("submit", (event) => {
            event.preventDefault();
            this.queryTable(document, table, { question: this.el["modal-body"].querySelector("#table-question").value.trim() }, event.currentTarget.querySelector("button"));
        });
        this.el["modal-body"].querySelector("#table-structured-form")?.addEventListener("submit", (event) => {
            event.preventDefault();
            const body = {};
            const filterColumn = this.el["modal-body"].querySelector("#table-filter-column").value;
            const filterValue = this.el["modal-body"].querySelector("#table-filter-value").value.trim();
            if (filterColumn && filterValue) body.filters = [{ column: filterColumn, op: this.el["modal-body"].querySelector("#table-filter-op").value, value: filterValue }];
            const groupColumn = this.el["modal-body"].querySelector("#table-group-column").value;
            if (groupColumn) body.group_by = [groupColumn];
            const aggregate = this.el["modal-body"].querySelector("#table-metric-agg").value;
            if (aggregate) body.metrics = [{ agg: aggregate, column: this.el["modal-body"].querySelector("#table-metric-column").value }];
            this.queryTable(document, table, body, event.currentTarget.querySelector("button[type=submit]"));
        });
    }

    async queryTable(document, table, body, button) {
        const resultBox = this.el["modal-body"].querySelector("#table-query-result");
        if (button) button.disabled = true;
        resultBox.innerHTML = '<div class="command-empty">查询中</div>';
        try {
            const data = await this.api(`/documents/${encodeURIComponent(document.id)}/tables/${encodeURIComponent(table.table_id)}/query`, { method: "POST", body: { ...body, limit: 200 } });
            const columns = data.columns || [];
            const rows = data.rows || [];
            resultBox.innerHTML = `<div class="version-meta"><span>${this.esc({ llm: "自然语言转 SQL", rules: "规则解析", structured: "结构化查询", explicit_sql: "SQL", browse: "浏览" }[data.method] || data.method || "查询")}</span><span>${Number(data.row_count || 0)} 行</span><span>${this.esc(data.sheet || "")}</span></div>
                <div class="table-grid-wrap"><table class="table-grid"><thead><tr>${columns.map((column) => `<th>${this.esc(column)}</th>`).join("")}</tr></thead><tbody>${rows.map((row) => `<tr>${columns.map((column) => `<td>${this.esc(row[column] ?? "")}</td>`).join("")}</tr>`).join("")}</tbody></table></div>
                <details><summary>查看执行的 SQL</summary><pre class="table-sql">${this.esc(data.sql || "")}</pre></details>`;
        } catch (error) {
            resultBox.innerHTML = `<div class="command-empty">${this.esc(error.message)}</div>`;
        } finally {
            if (button) button.disabled = false;
        }
    }

    async openDocChunks(source, document = null) {
        const box = this.el["docs-content"];
        box.innerHTML = '<div class="command-empty">加载中</div>';
        const params = new URLSearchParams();
        if (this.currentKb?.id) params.set("kb_id", this.currentKb.id);
        params.set("limit", "200");
        try {
            const data = await this.api(`/documents/${encodeURIComponent(source)}/chunks?${params}`);
            this.el["docs-back"].hidden = false;
            this.el["docs-filter"].hidden = true;
            this.renderChunks(source, data.chunks || [], document);
        } catch (error) {
            box.innerHTML = `<div class="command-empty">${this.esc(error.message)}</div>`;
        }
    }

    renderChunks(source, chunks, document = null) {
        const box = this.el["docs-content"];
        const detailHead = document ? `<header class="docs-detail-head">
            <div>
                <h3>${this.esc(document.title || source)}</h3>
                <div class="docs-detail-meta">${Number(document.chunks || chunks.length)} 分块 · ${this.esc(document.doc_status || "active")} · ${this.esc(document.index_status || "indexed")}</div>
            </div>
            ${this.documentActionsMarkup(document)}
        </header>` : `<h3 class="docs-doc-title">${this.esc(source)}</h3>`;
        if (!chunks.length) {
            box.innerHTML = `${detailHead}<div class="command-empty">暂无分块</div>`;
            if (document) this.bindDocumentActions(box, document);
            return;
        }
        const sorted = chunks.slice().sort((a, b) => Number(a.metadata?.chunk_index || 0) - Number(b.metadata?.chunk_index || 0));
        box.innerHTML = `${detailHead}${sorted.map((chunk, index) => {
            const heading = chunk.metadata?.chunk_prefix || chunk.metadata?.breadcrumb || "";
            return `<article class="chunk-card" data-chunk="${this.esc(chunk.id)}">
                <div class="chunk-head">
                    <span class="muted small">${index + 1}${heading ? ` · ${this.esc(heading)}` : ""}</span>
                    <button class="btn btn-secondary btn-sm chunk-save" type="button">保存</button>
                </div>
                <textarea class="chunk-text" rows="4" aria-label="分块 ${index + 1}">${this.esc(chunk.text || "")}</textarea>
            </article>`;
        }).join("")}`;
        box.querySelectorAll(".chunk-card").forEach((card) => {
            card.querySelector(".chunk-save").addEventListener("click", () => this.saveChunk(card.dataset.chunk, card));
        });
        if (document) this.bindDocumentActions(box, document);
    }

    async saveChunk(chunkId, card) {
        const text = card.querySelector(".chunk-text").value.trim();
        if (!text) {
            this.showAlert("内容不能为空", "error");
            return;
        }
        const params = new URLSearchParams();
        if (this.currentKb?.id) params.set("kb_id", this.currentKb.id);
        const button = card.querySelector(".chunk-save");
        button.disabled = true;
        try {
            await this.api(`/documents/chunks/${encodeURIComponent(chunkId)}?${params}`, { method: "PATCH", body: { text } });
            this.showAlert("已保存");
        } catch (error) {
            this.showAlert(`保存失败：${error.message}`, "error");
        } finally {
            button.disabled = false;
        }
    }

    openModal(title, content, mono = false) {
        this.el["modal-title"].textContent = title;
        this.el["modal-body"].textContent = content;
        this.el["modal-body"].style.fontFamily = mono ? 'ui-monospace, "SFMono-Regular", Consolas, monospace' : "";
        this.openModalElement(this.el.modal);
    }

    openModalElement(element) {
        if (!element) return;
        this.lastFocus = document.activeElement;
        document.querySelectorAll(".modal.active").forEach((modal) => modal.classList.remove("active"));
        this.el["app-layout"].inert = true;
        element.querySelectorAll(".modal-body, .modal-content").forEach((node) => {
            node.scrollTop = 0;
        });
        element.classList.add("active");
        const field = Array.from(element.querySelectorAll("input:not([type='hidden']), textarea, select"))
            .find((candidate) => candidate.offsetParent !== null && !candidate.disabled);
        const focusable = field || element.querySelector(".modal-close");
        requestAnimationFrame(() => focusable?.focus({ preventScroll: true }));
    }

    closeAllModals() {
        clearTimeout(this.tasksTimer);
        const active = document.querySelectorAll(".modal.active");
        if (!active.length) return;
        active.forEach((modal) => modal.classList.remove("active"));
        this.el["app-layout"].inert = false;
        if (this.lastFocus && document.contains(this.lastFocus)) this.lastFocus.focus();
    }

    setRichText(element, value) {
        if (!element) return;
        element.innerHTML = this.renderMarkdown(String(value ?? ""));
    }

    renderMarkdown(value) {
        const codeBlocks = [];
        let source = String(value ?? "").replace(/```([^\n]*)\n([\s\S]*?)```/g, (_, language, code) => {
            const index = codeBlocks.length;
            codeBlocks.push(`<pre><code${language ? ` data-language="${this.esc(language.trim())}"` : ""}>${this.esc(code.replace(/\n$/, ""))}</code></pre>`);
            return `\u0001CODE${index}\u0002`;
        });
        source = this.esc(source);
        const blocks = source.split(/\n{2,}/).map((block) => block.trim()).filter(Boolean).map((block) => {
            const heading = block.match(/^(#{1,6})\s+(.+)$/);
            if (heading) return `<h3>${this.inlineMarkdown(heading[2])}</h3>`;
            const lines = block.split("\n");
            if (lines.length && lines.every((line) => /^(?:[-*]|\d+\.)\s+/.test(line))) {
                const ordered = /^\d+\.\s+/.test(lines[0]);
                const items = lines.map((line) => `<li>${this.inlineMarkdown(line.replace(/^(?:[-*]|\d+\.)\s+/, ""))}</li>`).join("");
                return ordered ? `<ol>${items}</ol>` : `<ul>${items}</ul>`;
            }
            return `<p>${lines.map((line) => this.inlineMarkdown(line)).join("<br>")}</p>`;
        });
        return blocks.join("").replace(/\u0001CODE(\d+)\u0002/g, (_, index) => codeBlocks[Number(index)] || "");
    }

    inlineMarkdown(value) {
        return String(value)
            .replace(/`([^`]+)`/g, "<code>$1</code>")
            .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    }

    showAlert(message, type = "success") {
        const container = document.getElementById("alert-container");
        if (!container) return;
        const alert = document.createElement("div");
        alert.className = `alert alert-${type}`;
        alert.textContent = message;
        container.replaceChildren(alert);
        setTimeout(() => alert.remove(), 4200);
    }

    icon(name) {
        const icons = {
            upload: '<svg viewBox="0 0 20 20" aria-hidden="true"><path d="M10 13V3m0 0L6.5 6.5M10 3l3.5 3.5M4 12v4h12v-4"/></svg>',
            link: '<svg viewBox="0 0 20 20" aria-hidden="true"><path d="M8.2 11.8a3.2 3.2 0 0 0 4.5 0l2-2a3.2 3.2 0 0 0-4.5-4.5l-1 1M11.8 8.2a3.2 3.2 0 0 0-4.5 0l-2 2a3.2 3.2 0 0 0 4.5 4.5l1-1"/></svg>',
            search: '<svg viewBox="0 0 20 20" aria-hidden="true"><circle cx="9" cy="9" r="5.5"/><path d="m13 13 4 4"/></svg>',
            copy: '<svg viewBox="0 0 20 20" aria-hidden="true"><rect x="6" y="6" width="9" height="9" rx="2"/><path d="M12 6V5a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v4a2 2 0 0 0 2 2h1"/></svg>',
            edit: '<svg viewBox="0 0 20 20" aria-hidden="true"><path d="m12.5 4 3.5 3.5-8 8H4.5V12z"/><path d="m11 5.5 3.5 3.5"/></svg>',
            refresh: '<svg viewBox="0 0 20 20" aria-hidden="true"><path d="M16 10a6 6 0 1 1-1.8-4.2M16 3v4h-4"/></svg>',
            up: '<svg viewBox="0 0 20 20" aria-hidden="true"><path d="M6 9v7H3V9h3Zm0 6 2.5 1h4.2l2.1-5.2A1.7 1.7 0 0 0 13.2 8H10l.5-3.4A1.6 1.6 0 0 0 8.9 3L6 9Z"/></svg>',
            down: '<svg viewBox="0 0 20 20" aria-hidden="true"><path d="M6 11V4H3v7h3Zm0-6 2.5-1h4.2l2.1 5.2A1.7 1.7 0 0 1 13.2 12H10l.5 3.4A1.6 1.6 0 0 1 8.9 17L6 11Z"/></svg>',
        };
        return icons[name] || "";
    }

    esc(value) {
        return String(value ?? "").replace(/[&<>"']/g, (character) => ({
            "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
        }[character]));
    }
}

document.addEventListener("DOMContentLoaded", () => {
    window.zhigeApp = new ChatApp();
});
