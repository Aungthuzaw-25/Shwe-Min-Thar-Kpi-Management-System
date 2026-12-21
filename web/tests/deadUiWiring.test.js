import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const webDirectory = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(webDirectory, "../..");
const read = (p) => fs.readFileSync(path.join(repoRoot, p), "utf8");

// Dead-UI guard (Zenn, 2026-12-19): never remove broken UI, wire it.
// These pins keep the three QA-audit fixes from regressing.
describe("dead UI wiring", () => {
  it("CSP bridge resolves numeric/boolean/null literals", () => {
    const bridge = read("static/js/csp-event-bridge.js");
    expect(bridge).toContain("return Number(value)");
    expect(bridge).toContain('value === "true"');
    expect(bridge).toContain('value === "false"');
    expect(bridge).toContain('value === "null"');
  });

  it("deleteTask is defined and calls the DELETE task API", () => {
    const tasks = read("templates/dashboard/tasks.njk");
    expect(tasks).toContain("async function deleteTask(id)");
    expect(tasks).toContain("method: 'DELETE'");
  });

  it("departed restore/delete live in shared departed-records.js", () => {
    const shared = read("static/js/departed-records.js");
    expect(shared).toContain("window.restoreUser");
    expect(shared).toContain("window.permanentDeleteUser");
    expect(shared).toContain("/restore");
    expect(shared).toContain("/permanent");
  });
});
