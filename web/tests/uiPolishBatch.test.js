import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const webDirectory = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(webDirectory, "../..");
const read = (relative) => fs.readFileSync(path.join(repoRoot, relative), "utf8");

const designSystem = read("static/css/design-system.css");
const liquidGlass = read("static/css/liquid-glass-theme.css");
const notificationsCss = read("static/css/notifications.css");
const notificationsJs = read("static/js/notifications.js");
const baseLayout = read("templates/layouts/base.njk");
const employeeLayout = read("templates/layouts/employee_base.njk");
const execDashboardJs = read("static/js/executive-dashboard.js");
const execDashboardCss = read("static/css/executive-dashboard.css");
const kdDashboardJs = read("static/js/superadmin-executive-dashboard.js");
const kdShellJs = read("static/js/kd-superadmin-dashboard.js");
const kdDashboardCss = read("static/css/kd-superadmin-dashboard.css");
const settingsTemplate = read("templates/dashboard/system_settings.njk");
const usersTemplate = read("templates/dashboard/users.njk");
const loginTemplate = read("templates/auth/login.njk");
const kpiJs = read("static/js/superadmin-kpi.js");
const kpiGlassCss = read("static/css/superadmin-kpi-glass.css");

describe("UI polish batch 2026-11-25 — fix 1: mobile header + toast queue", () => {
  it("mobile off-canvas sidebar is flush (no margin sliver when translated off screen)", () => {
    // The rail margin lives in liquid-glass-theme.css: the base rule sets
    // 14px, the <=1023px block sets 10px — both would peek out as a sliver
    // when the drawer is translated -100%. The <=767px block (later in the
    // same file, same selector) zeroes it, and squares the corners too.
    const mobile = liquidGlass.slice(liquidGlass.indexOf("@media (max-width: 767px)", liquidGlass.indexOf("margin: 10px;")));
    expect(mobile).toContain("width: min(290px, 86vw);");
    expect(mobile).toContain("margin: 0;");
    expect(mobile).toContain("border-radius: 0;");
  });

  it("mobile topbar actions stay right-aligned with the identity text hidden (avatar only)", () => {
    const mobile = designSystem.slice(designSystem.indexOf("@media (max-width: 767px)"));
    expect(mobile).toContain(".app-topbar__actions { margin-left: auto; }");
    expect(mobile).toContain(".app-topbar__user { display: none; }");
  });

  it("mobile brand never wraps mid-word", () => {
    expect(baseLayout).toContain('class="text-lg font-bold tracking-wide truncate whitespace-nowrap min-w-0"');
  });

  it("showToast keeps at most one toast visible (new toast replaces the old one)", () => {
    expect(notificationsJs).toContain('container.querySelectorAll(".app-toast").forEach((old) => old.remove());');
    expect(baseLayout).toContain("container.replaceChildren();");
    expect(employeeLayout).toContain("container.replaceChildren();");
  });

  it("toasts auto-dismiss after 4s", () => {
    expect(notificationsJs).toMatch(/function showToast\(message, type = "info", duration = 4000,/);
  });

  it("toast container sits below the topbar (desktop) and below the single mobile bar", () => {
    expect(notificationsCss).toContain("top: 76px;");
    expect(notificationsCss).toContain("@media (max-width: 767px) {");
    const mobile = notificationsCss.slice(notificationsCss.indexOf("@media (max-width: 767px)"));
    // ONE 56px bar now, so 56 + 12 gap = 68 (was 124 for the two stacked bars).
    expect(mobile).toContain("top: 68px;");
    // Both layouts let the stylesheet own the position (same as the login page).
    expect(baseLayout).toContain('<div id="toastContainer" class="app-toast-container"></div>');
    expect(employeeLayout).toContain('<div id="toastContainer" class="app-toast-container"></div>');
  });
});

describe("UI polish batch 2026-11-25 — fix 1b: ONE unified mobile header (Zenn verdict)", () => {
  it("the brand + hamburger bar lives INSIDE the topbar, not as a sibling above it", () => {
    const header = baseLayout.slice(baseLayout.indexOf('<header class="app-topbar">'), baseLayout.indexOf("</header>"));
    expect(header).toContain("exec-mobile-sidebar-toggle");
    expect(header).toContain('onclick="toggleMobileSidebar()"');
    // No standalone bar left above the header: the old sibling carried its
    // own red background, padding and shadow — the toggle div must not.
    const toggleDiv = header.slice(header.indexOf("exec-mobile-sidebar-toggle") - 60, header.indexOf("exec-mobile-sidebar-toggle") + 120);
    expect(toggleDiv).not.toContain("bg-kpi-red");
    expect(toggleDiv).not.toContain("shadow-md");
    expect(baseLayout).not.toContain('class="exec-mobile-sidebar-toggle md:hidden flex items-center justify-between');
  });

  it("at mobile the header is one flush bar (no margin inset, no rounded pill)", () => {
    const mobile = liquidGlass.slice(liquidGlass.indexOf("@media (max-width: 767px)", liquidGlass.indexOf("margin: 10px;")));
    expect(mobile).toContain(".app-shell main.flex-1 {\n    /* Flush header: the 10px margin from the <=1023px block above would");
    expect(mobile).toContain("margin: 0;");
    expect(mobile).toContain(".app-shell .app-topbar {\n    min-height: 56px;\n    padding: 0 14px;\n    gap: 12px;");
    expect(mobile).toContain("border-radius: 0;");
  });

  it("the toggle div inside the header paints no block of its own", () => {
    const mobile = liquidGlass.slice(liquidGlass.indexOf("@media (max-width: 767px)", liquidGlass.indexOf("margin: 10px;")));
    expect(mobile).toContain("body.app-shell .app-topbar .exec-mobile-sidebar-toggle {");
    expect(mobile).toContain("background: transparent;");
    expect(mobile).toContain("min-height: 0;");
    expect(mobile).toContain("padding: 0;");
  });

  it("mobile sign-out moves into the hamburger drawer — SA/Admin only, other roles keep theirs", () => {
    const mobile = designSystem.slice(designSystem.indexOf("@media (max-width: 767px)"));
    expect(mobile).toContain(".app-shell:has(.exec-mobile-sidebar-toggle) .app-topbar__actions > button[aria-label=\"Sign out\"]");
    expect(mobile).toContain("display: none;");
    // The drawer itself still carries a logout button (base.njk sidebar).
    expect(baseLayout).toContain("handleLogout()");
  });
});

describe("UI polish batch 2026-11-25 — fix 2: no 'undefined' in the period label", () => {
  it("a period without a stored status falls back to 'Current period'", () => {
    expect(execDashboardJs).toContain("? String(option.status).replaceAll('_', ' ')");
    expect(execDashboardJs).toContain(": 'Current period';");
    expect(execDashboardJs).not.toContain("`${option.label} · ${String(option.status).replaceAll('_', ' ')}`");
  });
});

describe("UI polish batch 2026-11-25 — fix 3: SA dashboard no-data empty state", () => {
  it("a successful load with no finalized results renders the designed empty state, not the dash wall", () => {
    expect(kdDashboardJs).toContain("function renderNoDataEmptyState()");
    expect(kdDashboardJs).toContain("No finalized results yet");
    expect(kdDashboardJs).toContain('href="/superadmin/kpi-upload">Import template</a>');
    expect(kdDashboardJs).toMatch(/if \(!summaryAvailable\) \{\s*renderNoDataEmptyState\(\);/);
  });

  it("the empty state spans the whole primary row and is centred", () => {
    expect(kdDashboardCss).toContain("section.exec-primary-empty");
    expect(kdDashboardCss).toContain("grid-column: 1 / -1;");
    expect(kdDashboardCss).toContain(".exec-empty-icon");
  });

  it("a real fetch failure still shows the red banner and the unavailable wall", () => {
    expect(kdDashboardJs).toContain("function showDashboardError(error)");
    expect(kdDashboardJs).toMatch(/showDashboardError[\s\S]*?renderUnavailableDashboard\(\);/);
    expect(kdDashboardJs).toContain("errorPanel.hidden = false;");
  });

  it("the card decorator does not prepend a second icon onto the empty state", () => {
    // addPrimaryIcons gives every primary card a tile by index — the empty
    // state already carries its own .exec-empty-icon, so it must be skipped
    // or the card shows the same trend glyph twice.
    expect(kdShellJs).toContain('card.querySelector(".kd-icon-tile, .exec-empty-icon")');
  });
});

describe("UI polish batch 2026-11-25 — fix 5: real toggle switches on settings rows", () => {
  it("the shared switch is a 44px track with a knob, checked + focus states", () => {
    expect(designSystem).toContain(".app-switch { position: relative; display: inline-flex; flex-shrink: 0; width: 44px; height: 24px; }");
    expect(designSystem).toContain(".app-switch__track { display: block; width: 44px; height: 24px;");
    expect(designSystem).toContain(".app-switch input:checked + .app-switch__track { background:");
    expect(designSystem).toContain(".app-switch input:focus-visible + .app-switch__track { outline:");
    // The knob must not swallow clicks: it paints above the invisible
    // input, so without pointer-events: none the knob's area never toggles.
    expect(designSystem).toContain(".app-switch__track, .app-switch__knob { pointer-events: none; }");
  });

  it("all settings checkbox rows use the switch markup with the same ids", () => {
    // Three rows converted by this batch, plus the two KPI Settings rows
    // that arrived already converted (PR #133, fac3748 pattern).
    for (const id of ["set_pwd_complex", "set_pwd_expire", "superadminLockoutEnabled", "kpiAllowCustomPeriodUpload", "kpiSystemAttendanceEnabled"]) {
      expect(settingsTemplate).toMatch(new RegExp(`class="app-switch">\\s*<input[^>]*id="${id}"`));
    }
    expect(settingsTemplate.match(/class="app-switch"/g).length).toBe(5);
    // No square-checkbox sizing classes remain on those rows.
    expect(settingsTemplate).not.toMatch(/id="(set_pwd_complex|set_pwd_expire|superadminLockoutEnabled)"[^>]*accent-blue/);
    expect(settingsTemplate).not.toMatch(/accent-blue[^>]*id="(set_pwd_complex|set_pwd_expire|superadminLockoutEnabled)"/);
    // The native checkbox stays in the DOM — same save behaviour.
    expect(settingsTemplate).toContain("superadminLockoutEnabled').addEventListener('change'");
  });
});

describe("UI polish batch 2026-11-25 — fix 6: hero title never wraps mid-phrase", () => {
  it("the executive header wraps so the filter row drops below the title when it does not fit", () => {
    expect(execDashboardCss).toContain(".executive-header { flex-wrap: wrap; }");
    expect(execDashboardCss).toContain(".executive-header > div:first-child { flex: 1 1 auto; min-width: 0; }");
  });
});

describe("UI polish batch 2026-11-25 — fix 7: suggestion dropdown flips above", () => {
  it("the dropdown is placed above the field when there is no room below it", () => {
    expect(kpiJs).toContain("function placeSuggestBox(box, field)");
    expect(kpiJs).toContain("box.classList.toggle('kg-suggest--above', below < box.offsetHeight && above > below);");
    expect(kpiJs).toContain("placeSuggestBox(box, field);");
    expect(kpiGlassCss).toContain(".kg-category-suggest.kg-suggest--above,.kg-rule-suggest.kg-suggest--above{top:auto;bottom:100%;margin-top:0;margin-bottom:4px}");
    // Height stays capped so the box can never cover the whole modal.
    expect(kpiGlassCss).toContain(".kg-category-suggest{position:absolute;left:0;right:0;top:100%;margin-top:4px;z-index:40;");
    expect(kpiGlassCss).toContain("max-height:220px;overflow-y:auto;");
  });
});

describe("UI polish batch 2026-11-25 — fix 4: users table identity columns stick", () => {
  it("checkbox + User columns stick while the table scrolls sideways (desktop)", () => {
    expect(usersTemplate).toContain(".workspace-table table th:first-child,");
    expect(usersTemplate).toContain(".workspace-table table th:nth-child(2),");
    expect(usersTemplate).toContain("position: sticky;");
    expect(usersTemplate).toContain("left: 40px;");
    // The scroll wrapper itself is unchanged — the table still scrolls
    // inside the card, never past the viewport.
    expect(usersTemplate).toContain("overflow-y-auto overflow-x-auto");
  });

  it("the first column is exactly 40px wide, so the User column's left: 40px is exact", () => {
    // w-10 alone is ignored by auto table layout (the column collapsed to
    // its 29px min-content in the live probe); min-w-10 is what holds 40px.
    expect(usersTemplate).toContain('class="px-2 py-3 sm:py-4 font-bold w-10 min-w-10 text-center"');
    expect(usersTemplate).toContain('<td class="px-2 py-4 sm:py-5 w-10 min-w-10 text-center">');
  });
});

describe("UI polish batch 2026-11-25 — fix 8: login marquee is not clipped", () => {
  it("the ticker keeps its bottom padding and never shrinks out of the 100dvh column", () => {
    // Verified live + pixel-checked against the evidence shot: the marquee
    // is NOT clipped on current main (text ends 25px above the viewport
    // edge at 1280x800; the mid-word start is the scroll animation). These
    // two rules are what keep it that way: flex-shrink: 0 stops the column
    // squeezing the ticker out, and the 1rem bottom padding keeps the
    // glyphs off the viewport edge.
    expect(loginTemplate).toContain("flex-shrink: 0;");
    expect(loginTemplate).toContain("padding: 0.6rem 0 1rem;");
  });
});
