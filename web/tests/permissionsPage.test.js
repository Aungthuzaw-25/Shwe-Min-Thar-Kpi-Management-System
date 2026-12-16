import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const webDirectory = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(webDirectory, "../..");
const read = (relative) => fs.readFileSync(path.join(repoRoot, relative), "utf8");

const template = read("templates/dashboard/permissions.njk");
const css = read("static/css/permissions.css");

describe("permissions page polish (visual only)", () => {
  it("loads its own house design layer and scopes it to the page", () => {
    expect(template).toContain('<link rel="stylesheet" href="/static/css/permissions.css">');
    expect(template).toContain('<div class="workspace-page permissions-page">');
    expect(css).toContain(".permissions-page");
  });

  it("control bars share the perm-controls hook in all three tabs", () => {
    expect(template.match(/class="perm-controls /g)).toHaveLength(3);
  });

  it("behaviour-critical hooks are untouched (script rewrites these class strings)", () => {
    // The inline script reassigns these classNames at runtime — the polish
    // must never rename them. (The user-matrix control changed from a
    // 3-button group to a toggle in the toggle task: the collector now
    // reads row data-pending instead of button classes.)
    // Subpages conversion: the tab bar is gone — views are separate
    // URLs with their own heading + panel visibility, not tab buttons.
    expect(template).toContain('id="permViewTitle"');
    expect(template).toContain('id="permViewSubtitle"');
    expect(template).toContain('function applyPermView()');
    expect(template).not.toContain('tab-btn');
    expect(template).toContain('row.dataset.pending');
    expect(template).toContain('id="saveRole"');
    expect(template).toContain('id="saveUserOverrides"');
    // Dialog standardization: the page's own confirm box was retired —
    // showConfirm now delegates to the shared appConfirm (same title,
    // body, Cancel/Confirm buttons and true/false result).
    expect(template).toContain('return window.appConfirm(body, { title });');
    expect(template).not.toContain('id="confirmModal"');
  });

  it("tab-button rules are gone with the subpages conversion (views are URLs, not tabs)", () => {
    expect(css).not.toContain('.tab-btn');
  });

  it("primary actions use the house ink/primary pair", () => {
    expect(css).toMatch(/#saveRole,\s*\.permissions-page #saveUserOverrides,\s*#confirmModal #confirmOk \{\s*background: #1c2b3a;/);
  });

  it("matrices, group cards and tables are restyled under the page scope", () => {
    expect(css).toContain(".permissions-page .perm-group");
    expect(css).toContain(".permissions-page .user-perm-group");
    expect(css).toContain(".permissions-page .perm-row:hover");
    expect(css).toContain(".permissions-page #auditTable .bg-blue-100");
    expect(css).toContain(".permissions-page .perm-toggle");
  });

  it("disabled selects keep their disabled look (focus/glass rules skip them)", () => {
    expect(css).toContain(".permissions-page select:not(:disabled)");
  });

  it("carries the Super-Admin-only Download permission section (Stage 3 filled the mount point)", () => {
    expect(template).toContain('id="download-permission-section"');
    expect(template).toContain('{% if user_role == "Super Admin" %}');
  });
});

// Bug (Zenn screenshot, 2026-12-16): the Download permission card sat
// outside the view panels, so it appeared on Roles, User Overrides AND
// Audit. It belongs on the Roles view only, under the matrix.
describe("download permission card: Roles view only", () => {
  it("section sits inside #rolesPanel, before the other panels", () => {
    const roles = template.indexOf('id="rolesPanel"');
    const download = template.indexOf('id="download-permission-section"');
    const users = template.indexOf('id="usersPanel"');
    const audit = template.indexOf('id="auditPanel"');
    expect(roles).toBeGreaterThan(-1);
    expect(download).toBeGreaterThan(roles);
    expect(download).toBeLessThan(users);
    expect(download).toBeLessThan(audit);
  });

  it("stays Super-Admin-only (absent from the DOM for other roles)", () => {
    const gate = template.indexOf('{% if user_role == "Super Admin" %}');
    const download = template.indexOf('id="download-permission-section"');
    expect(gate).toBeGreaterThan(-1);
    expect(gate).toBeLessThan(download);
    expect(template.match(/id="download-permission-section"/g)).toHaveLength(1);
  });
});
