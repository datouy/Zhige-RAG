import { existsSync, readFileSync } from "node:fs";

const path = process.argv[2] || "test-results/playwright.json";
if (!existsSync(path)) {
  console.log(`::error title=playwright::JSON report missing: ${path}`);
  process.exit(0);
}

const report = JSON.parse(readFileSync(path, "utf8"));
let count = 0;
for (const suite of report.suites || []) {
  const visit = (item) => {
    for (const spec of item.specs || []) {
      for (const test of spec.tests || []) {
        if (test.status === "unexpected" || test.outcome === "unexpected") {
          count += 1;
          const title = [...(spec.title ? [spec.title] : []), ...(item.title ? [item.title] : [])].join(" / ");
          const error = test.results?.find((result) => result.error)?.error?.message || "Playwright test failed";
          const clean = String(error).replace(/\r?\n/g, " ").slice(0, 1800);
          console.log(`::error title=playwright ${title}::${clean}`);
        }
      }
    }
    for (const child of item.suites || []) visit(child);
  };
  visit(suite);
}
if (!count) {
  console.log("::error title=playwright::No failed testcase in JSON report; inspect webServer and dependency logs.");
}
