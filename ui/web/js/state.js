/**
 * Central frontend state container.
 *
 * ChatApp keeps its public property names for compatibility, while all declared
 * mutable fields are stored and updated through this single state layer.
 */
class AppState {
    constructor(initial = {}) {
        this.values = { ...initial };
        this.revision = 0;
        this.listeners = new Set();
    }

    attach(target, keys) {
        keys.forEach((key) => {
            if (Object.prototype.hasOwnProperty.call(target, key)) return;
            Object.defineProperty(target, key, {
                configurable: true,
                enumerable: true,
                get: () => this.values[key],
                set: (value) => this.update(key, value),
            });
        });
    }

    update(key, value) {
        if (Object.is(this.values[key], value)) return;
        this.values[key] = value;
        this.revision += 1;
        this.listeners.forEach((listener) => listener(key, value, this.revision));
    }

    get(key) {
        return this.values[key];
    }

    snapshot() {
        return { ...this.values };
    }

    subscribe(listener) {
        this.listeners.add(listener);
        return () => this.listeners.delete(listener);
    }
}

window.AppState = AppState;
window.createAppState = () => new AppState({
    ws: null,
    agentWs: null,
    connected: false,
    isStreaming: false,
    activeRequestId: null,
    activeSocket: null,
    topK: 8,
    directMode: false,
    agentMode: false,
    currentKb: null,
    knowledgeBases: [],
    agents: [],
    activeAgent: null,
    mcpServers: [],
    connectors: [],
    pendingAgentPersist: null,
    currentSession: null,
    sessions: [],
    currentSources: [],
    lastUserQuery: "",
    citationSequence: 0,
    documents: [],
    ingestJobs: [],
    tasksTimer: null,
    searchHits: [],
    searchConflicts: [],
    webSearchResults: [],
    searchAllKbs: false,
    searchSequence: 0,
    searchTimer: null,
    reconnectTimer: null,
    authStatus: null,
    currentUser: null,
    authGateActive: false,
    appBootstrapped: false,
    onboarding: null,
    currentVerification: null,
    currentTimings: {},
    completedRequestId: null,
    lastAssistantMessage: null,
    feedbackContext: null,
    agentTemplates: [],
    agentMaxSteps: 5,
    agentSelectedTools: null,
    agentToolsRendered: false,
    lastFocus: null,
    adminTab: "overview",
    adminTeamData: null,
    evaluationResult: null,
    pendingUploadFiles: [],
    versionDocuments: [],
    currentVersionDocument: null,
    currentVersions: [],
    governanceReminders: [],
    governanceDetail: null,
    el: {},
    capabilities: null,
    aclTemplates: [],
});
