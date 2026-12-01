import { spawn } from "node:child_process";
import { rmSync, mkdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { resolve } from "node:path";

const root = resolve(fileURLToPath(new URL(".", import.meta.url)), "..");
const runtime = resolve(root, ".e2e-runtime");
rmSync(runtime, { recursive: true, force: true });
mkdirSync(runtime, { recursive: true });

const child = spawn(
  process.env.PYTHON || "python",
  ["-m", "uvicorn", "api.main:app", "--host", "127.0.0.1", "--port", "8765"],
  {
    cwd: root,
    stdio: "inherit",
    env: {
      ...process.env,
      RAG_DATA_DIR: runtime,
      DB_PATH: resolve(runtime, "users.db"),
      LLM_BACKEND: "extractive",
      EMBEDDING_BACKEND: "onnx",
      ZHIGE_AUTH_MODE: "local",
      WEB_SEARCH_ENABLED: "false",
      RAG_WARMUP: "0",
      APP_VERSION: "0.4.0",
      PYTHONUTF8: "1",
    },
  },
);

for (const signal of ["SIGINT", "SIGTERM"]) {
  process.on(signal, () => child.kill(signal));
}
child.on("exit", (code) => process.exit(code ?? 1));
