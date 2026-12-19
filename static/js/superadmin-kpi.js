const API_BASE = "/api/v1/kpi";
    const DEPARTMENTS_API = "/api/v1/departments";
    let categoryIndex = 0;
    let deductionIndex = 0;

    // 🌟 SECURITY FIX: Global HTML Escape Function
    const escapeHTML = window.escapeHTML;

    // Dates shown to the user are always Asia/Yangon, never a slice of
    // the UTC date part (an instant at 18:00Z is already the next day
    // in Yangon). Same pattern as kpi_periods.njk formatDate /
    // formatPeriodEnd: the period end is exclusive, so the last shown
    // day is one millisecond earlier. Naive values are UTC instants,
    // so a missing designator is read as Z.
    function formatYangonDate(value) {
        if (!value) return "";
        const text = String(value);
        const normalized = /(?:Z|[+-]\d{2}:\d{2})$/.test(text) ? text : `${text}Z`;
        const date = new Date(normalized);
        if (Number.isNaN(date.getTime())) return text;
        return new Intl.DateTimeFormat('en-GB', { day: '2-digit', month: 'short', year: 'numeric', timeZone: 'Asia/Yangon' }).format(date);
    }

    function formatYangonPeriodEnd(value) {
        if (!value) return "";
        const date = new Date(/(?:Z|[+-]\d{2}:\d{2})$/.test(String(value)) ? String(value) : `${value}Z`);
        if (Number.isNaN(date.getTime())) return String(value);
        return formatYangonDate(new Date(date.getTime() - 1).toISOString());
    }

    const showToast = window.showToast;

    const MYANMAR_DIGITS = "၀၁၂၃၄၅၆၇၈၉";
    function normalizeBuilderNumber(raw) {
        let out = "";
        let dotSeen = false;
        for (const ch of String(raw ?? "")) {
            const my = MYANMAR_DIGITS.indexOf(ch);
            if (my !== -1) { out += String(my); continue; }
            if (ch >= "0" && ch <= "9") { out += ch; continue; }
            if (ch === "." && !dotSeen) { dotSeen = true; out += ch; continue; }
            if (ch === "-" && out === "") { out += ch; continue; }
        }
        return out;
    }

    function initializeKpiPage() {
        const formulaModal = document.getElementById("formulasModal");
        if (formulaModal && formulaModal.parentElement !== document.body) {
            document.body.appendChild(formulaModal);
        }

        initializeFormulaCardActions();
        fetchDepartments();
        loadDepartmentKPIs().then(() => openFormulaFromQuery());
        initPeriodReadiness();

        // Subpage views, not tabs: one view per URL. Mirrors the Users
        // subpages pattern: ?view= is canonical, legacy ?tab= maps to
        // the matching view, unknown/missing view defaults to Formula
        // Workflow — never blank. Formula Workflow stays the default
        // because it is this page's landing view (the KPIs parent link
        // points here); the three sidebar children map to their views.
        const kpiView = resolveKpiView();
        canonicalizeKpiViewUrl(kpiView);
        applyKpiView(kpiView);
        document.getElementById("createFormulaButton")?.addEventListener("click", openFormulasModal);

        // Builder number fields are text inputs (inputmode=decimal):
        // type="number" silently rejects Myanmar digits (၃၀), so a
        // Burmese keyboard could not type a weight/count/deduct at
        // all — only the spinner worked. Normalize on input instead:
        // Myanmar digits become ASCII, one decimal point and a
        // leading minus survive, everything else is dropped. Empty
        // and partial values ("0.") stay while typing; save-time
        // parseFloat validation is unchanged.
        const applyNumberNormalization = (input) => {
            const normalized = normalizeBuilderNumber(input.value);
            if (normalized === input.value) return;
            const caret = input.selectionStart ?? normalized.length;
            const removedBeforeCaret = input.value.slice(0, caret).length
                - normalizeBuilderNumber(input.value.slice(0, caret)).length;
            input.value = normalized;
            // The weight total listener ran before normalization.
            if (input.classList.contains("cat-weight")) updateTotalWeightIndicator();
            const pos = Math.max(0, caret - removedBeforeCaret);
            try { input.setSelectionRange(pos, pos); } catch (e) { /* noop */ }
        };
        document.getElementById("categoriesContainer")?.addEventListener("input", (event) => {
            const input = event.target.closest?.(".cat-weight, .rule-val, .rule-score");
            if (input) applyNumberNormalization(input);
        });
        // Same Myanmar-digit fix for the intervention value field.
        document.getElementById("intervValue")?.addEventListener("input", (event) => {
            applyNumberNormalization(event.currentTarget);
        });

        // Category-name suggestions: rows are built dynamically, so wire
        // by delegation on the container. Timeliness inputs are readonly
        // and never get a dropdown.
        document.getElementById("categoriesContainer")?.addEventListener("focusin", (event) => {
            const input = event.target.closest?.(".cat-name");
            if (!input) return;
            loadCategorySuggestions().then(() => renderCategorySuggestions(input));
        });
        document.getElementById("categoriesContainer")?.addEventListener("input", (event) => {
            const input = event.target.closest?.(".cat-name");
            if (!input) return;
            renderCategorySuggestions(input);
            // The category changed, so any open rule dropdown for a
            // metric in this category shows the wrong context now.
            closeRuleSuggestions();
        });
        document.getElementById("categoriesContainer")?.addEventListener("click", (event) => {
            const chip = event.target.closest?.(".kg-suggest-chip");
            if (!chip || chip.closest(".kg-rule-suggest")) return;
            const field = chip.closest(".kg-category-name-field");
            const input = field?.querySelector(".cat-name");
            if (input) {
                input.value = chip.dataset.suggestName || "";
                input.dispatchEvent(new Event("input", { bubbles: true }));
                input.focus();
            }
            closeCategorySuggestions();
        });
        document.addEventListener("click", (event) => {
            if (!event.target.closest?.(".kg-category-name-field")) closeCategorySuggestions();
            if (!event.target.closest?.(".kg-metric-name-field")) closeRuleSuggestions();
        });
        document.addEventListener("keydown", (event) => {
            if (event.key === "Escape") {
                closeCategorySuggestions();
                closeRuleSuggestions();
            }
        });

        // Rule-name suggestions: same delegation pattern, on the metric
        // name fields. Fetched ONCE on Formula Builder load (the loader
        // below guards the single flight); chips are contextual — they
        // read the enclosing category's name at render time.
        loadRuleSuggestions();
        document.getElementById("categoriesContainer")?.addEventListener("focusin", (event) => {
            const input = event.target.closest?.(".ded-name");
            if (!input) return;
            loadRuleSuggestions().then(() => renderRuleSuggestions(input));
        });
        document.getElementById("categoriesContainer")?.addEventListener("input", (event) => {
            const input = event.target.closest?.(".ded-name");
            if (!input) return;
            renderRuleSuggestions(input);
        });
        document.getElementById("categoriesContainer")?.addEventListener("click", (event) => {
            const chip = event.target.closest?.(".kg-suggest-chip");
            if (!chip || !chip.closest(".kg-rule-suggest")) return;
            const field = chip.closest(".kg-metric-name-field");
            const input = field?.querySelector(".ded-name");
            if (input) {
                input.value = chip.dataset.suggestName || "";
                input.dispatchEvent(new Event("input", { bubbles: true }));
                input.focus();
            }
            closeRuleSuggestions();
        });

        document.getElementById("fDepartment")?.addEventListener("change", async function() {
            await loadPositionsForDepartment(this.value);
        });
    }

    function initializeFormulaCardActions() {
        const container = document.getElementById("formulaCardsContainer");
        if (!container || container.dataset.actionMenuInitialized === "true") return;
        container.dataset.actionMenuInitialized = "true";

        function closeMenus(exceptMenu = null) {
            container.querySelectorAll(".kg-action-menu:not([hidden])").forEach(menu => {
                if (menu === exceptMenu) return;
                menu.hidden = true;
                const toggle = container.querySelector(`[aria-controls="${menu.id}"]`);
                toggle?.setAttribute("aria-expanded", "false");
                menu.closest(".kg-formula-card")?.classList.remove("is-action-menu-open");
            });
        }

        container.addEventListener("click", event => {
            const button = event.target.closest("button");
            if (!button || !container.contains(button)) return;

            if (button.matches("[data-action-menu-toggle]")) {
                const menu = button.closest(".kg-action-menu-wrapper")?.querySelector(".kg-action-menu");
                if (!menu) {
                    console.error("Formula action menu is missing.");
                    return;
                }
                const shouldOpen = menu.hidden;
                closeMenus();
                if (shouldOpen) {
                    menu.hidden = false;
                    button.setAttribute("aria-expanded", "true");
                    button.closest(".kg-formula-card")?.classList.add("is-action-menu-open");
                }
                return;
            }

            if (button.matches("[data-formula-edit]")) {
                closeMenus();
                editFormula(button.dataset.formulaEdit);
            } else if (button.matches("[data-workflow-action]")) {
                closeMenus();
                workflowAction(button.dataset.formulaId, button.dataset.workflowAction);
            } else if (button.matches("[data-delete-formula]")) {
                closeMenus();
                deleteFormula(button.dataset.deleteFormula);
            } else if (button.matches("[data-close-formula]")) {
                closeMenus();
                closeFormula(button.dataset.closeFormula, button.dataset.formulaName || "This formula");
            } else if (button.matches("[data-revive-formula]")) {
                closeMenus();
                openReviveFormula(button.dataset.reviveFormula);
            } else if (button.matches("[data-view-formula]")) {
                closeMenus();
                openViewFormula(button.dataset.viewFormula);
            } else if (button.matches("[data-score-preview]")) {
                closeMenus();
                openScorePreview(button.dataset.scorePreview);
            }
        });

        document.addEventListener("click", event => {
            if (!event.target.closest?.(".kg-action-menu-wrapper")) closeMenus();
        });
        document.addEventListener("keydown", event => {
            if (event.key === "Escape") closeMenus();
        });
    }

    // Default view: Formula Workflow (this page's landing view).
    // A one-line change here flips the default if Core ever decides
    // the Records view should be the landing instead.
    const KPI_DEFAULT_VIEW = 'formulas';
    const KPI_VIEWS = {
        formulas: { title: 'Formula Workflow', subtitle: 'Formulas and their categories, weights, and deduction rules.', panel: 'formulas-tab' },
        records: { title: 'KPI Records (Edit)', subtitle: 'Current-cycle KPI records, scores, and grades.', panel: 'records-tab' },
        settings: { title: 'KPI On/Off by Level', subtitle: 'KPI generation switches per role level and department.', panel: 'settings-tab' },
    };
    function resolveKpiView() {
        const params = new URLSearchParams(window.location.search);
        const view = params.get('view');
        if (view === 'formulas' || view === 'records' || view === 'settings') return view;
        const tab = params.get('tab');
        if (tab === 'formulas' || tab === 'records' || tab === 'settings') return tab;
        return KPI_DEFAULT_VIEW;
    }
    function canonicalizeKpiViewUrl(view) {
        // Bookmarkable canonical URL. replaceState adds no history entry,
        // so back/forward between views still works: each view is a real
        // navigation that re-renders this page for that view. A failure
        // here must never block the panels, so it is guarded.
        // Unrelated params are PRESERVED (never rebuilt as a bare URL):
        // the ?formula=<name> deep link must survive, because
        // openFormulaFromQuery reads it asynchronously after the
        // formula list loads — stripping it silently never opens the
        // editor. Only view is set and legacy tab is dropped.
        try {
            const params = new URLSearchParams(window.location.search);
            if (params.get('view') !== view || params.has('tab')) {
                params.set('view', view);
                params.delete('tab');
                history.replaceState(null, '', '/superadmin/kpi?' + params.toString());
            }
        } catch { /* keep the resolved view; the panels still show */ }
    }
    function applyKpiView(view) {
        const meta = KPI_VIEWS[view];
        const title = document.getElementById('kpiViewTitle');
        if (title) title.textContent = meta.title;
        const subtitle = document.getElementById('kpiViewSubtitle');
        if (subtitle) subtitle.textContent = meta.subtitle;
        // Panels carry BOTH the `hidden` class AND the `hidden` attribute
        // (template markup); toggling only the class left every non-formula
        // panel invisible forever. Keep both in sync.
        document.querySelectorAll('.tab-content').forEach(el => {
            el.classList.add('hidden');
            el.hidden = true;
            el.classList.remove('animate-fade-in-up');
        });
        const targetPanel = document.getElementById(meta.panel);
        if (!targetPanel) {
            console.error(`KPI management panel not found: ${meta.panel}`);
            return;
        }
        targetPanel.classList.remove('hidden');
        targetPanel.hidden = false;
        void targetPanel.offsetWidth;
        targetPanel.classList.add('animate-fade-in-up');
        // Sidebar child highlight for the current view (Formula Workflow
        // has no child row — the KPIs parent stays highlighted by
        // active_page). The panel itself still opens/closes by its own
        // mechanism — untouched.
        document.querySelectorAll('#sidebar-submenu-kpis .sidebar-submenu__row').forEach((row) => {
            row.classList.toggle('sidebar-submenu__row--active', row.getAttribute('href') === '/superadmin/kpi?view=' + view);
        });
        // Per-view loaders only: records and settings load on their view
        // (as tab clicks used to trigger them). Formulas cards load in
        // init — the same load the tabbed page always ran, into its panel.
        if (view === 'records') loadEmployeeRecords();
        if (view === 'settings') loadDepartmentSettings();
    }

    async function fetchDepartments() {
        try {
            const res = await fetch(`${DEPARTMENTS_API}?is_active=true`);
            // 🛡️ AUTH FIX
            if (res.status === 401 || res.status === 403) { window.location.href = '/auth/login'; return; }
            if (!res.ok) throw new Error(`Department request failed (${res.status})`);
            const depts = await res.json();
            const select = document.getElementById("fDepartment");
            if (!select || !Array.isArray(depts)) return;
            depts.forEach(d => {
                select.innerHTML += `<option value="${d.id}">${escapeHTML(d.name)}</option>`;
            });
        } catch(err) { console.error("Error fetching departments:", err); }
    }

    // 1. FORMULAS WORKFLOW

    // Period links + lifecycle (backend contract: period_ids,
    // is_closed, closed_at, lifecycle_status on every formula).
    let formulaModalMode = "edit"; // "edit" | "revive" | "view"
    let formulaPeriodsLoadFailed = false;
    let lastFormulas = [];

    function encodeFormula(formula) {
        return encodeURIComponent(JSON.stringify(formula)).replaceAll("'", "%27");
    }

    async function loadFormulaPeriods(selectedIds) {
        const list = document.getElementById("fPeriodsList");
        if (!list) return;
        const selected = new Set((selectedIds || []).map(String));
        formulaPeriodsLoadFailed = false;
        list.innerHTML = '<p class="text-xs sm:text-sm text-slate-400 font-medium">Loading periods…</p>';
        try {
            const periods = [];
            let skip = 0;
            for (;;) {
                const res = await fetch(`${API_BASE}/periods?skip=${skip}&limit=100`);
                if (res.status === 401 || res.status === 403) { window.location.href = '/auth/login'; return; }
                if (!res.ok) throw new Error(`Periods request failed (${res.status})`);
                const page = await res.json();
                if (!Array.isArray(page)) throw new Error("Periods response must be an array.");
                periods.push(...page);
                if (page.length < 100) break;
                skip += 100;
            }
            periods.sort((a, b) => String(b.start_date || "").localeCompare(String(a.start_date || "")));
            if (periods.length === 0) {
                list.innerHTML = '<p class="text-xs sm:text-sm text-slate-400 font-medium">No periods exist yet. Create a period first (KPI Periods page), then link it here.</p>';
                return;
            }
            list.innerHTML = periods.map(p => {
                const status = String(p.status || "").toUpperCase();
                const chip = status === "OPEN"
                    ? "bg-emerald-50 text-emerald-700 border border-emerald-100"
                    : status === "DRAFT"
                        ? "bg-amber-50 text-amber-700 border border-amber-100"
                        : "bg-slate-50 text-slate-500 border border-slate-200";
                return `
                <label class="flex items-start gap-2.5 sm:gap-3 p-3 sm:p-3.5 rounded-xl border border-slate-200 bg-slate-50/60 hover:border-blue-300 cursor-pointer transition-colors">
                    <input type="checkbox" class="f-period-checkbox mt-0.5 w-4 h-4 accent-blue-700 shrink-0" value="${escapeHTML(p.id)}" ${selected.has(String(p.id)) ? "checked" : ""}>
                    <span class="flex-1 min-w-0">
                        <span class="block text-xs sm:text-sm font-bold text-slate-800 truncate">${escapeHTML(p.label || "Period")}</span>
                        <span class="block text-[10px] sm:text-xs text-slate-500 font-medium">${escapeHTML(formatYangonDate(p.start_date))} → ${escapeHTML(formatYangonPeriodEnd(p.end_date))}</span>
                    </span>
                    <span class="text-[8px] sm:text-[9px] font-extrabold uppercase tracking-widest px-2 py-1 rounded-md ${chip}">${escapeHTML(status || "—")}</span>
                </label>`;
            }).join("");
        } catch (error) {
            console.error("Failed to load periods for the formula form:", error);
            formulaPeriodsLoadFailed = true;
            list.innerHTML = '<p class="text-xs sm:text-sm text-red-500 font-semibold">Periods could not be loaded. Saving will leave the current period links unchanged.</p>';
        } finally {
            applyFormulaModalMode();
        }
    }

    function selectedFormulaPeriodIds() {
        return [...document.querySelectorAll(".f-period-checkbox:checked")].map(cb => cb.value);
    }

    function setFormulaModalLock(locked) {
        const modal = document.getElementById("formulasModal");
        if (!modal) return;
        modal.querySelectorAll("input, select, textarea").forEach(el => {
            if (el.classList.contains("f-period-checkbox")) return;
            el.disabled = locked;
        });
        document.getElementById("categoriesContainer")?.querySelectorAll("button, input, select, textarea").forEach(el => { el.disabled = locked; });
        const addBtn = modal.querySelector(".kg-add-category");
        if (addBtn) addBtn.disabled = locked;
    }

    function applyFormulaModalMode() {
        const saveBtn = document.getElementById("saveFormulaBtn");
        const hint = document.getElementById("fPeriodsHint");
        const checkboxes = document.querySelectorAll(".f-period-checkbox");
        if (formulaModalMode === "view") {
            setFormulaModalLock(true);
            checkboxes.forEach(cb => { cb.disabled = true; });
            if (saveBtn) saveBtn.style.display = "none";
            if (hint) hint.textContent = "This formula is closed. Its rules are kept exactly as they were; revive it with new periods to use it again.";
        } else if (formulaModalMode === "revive") {
            setFormulaModalLock(true);
            checkboxes.forEach(cb => { cb.disabled = false; });
            if (saveBtn) { saveBtn.style.display = ""; saveBtn.textContent = "Revive Formula"; }
            if (hint) hint.textContent = "Choose the period(s) this formula applies to now. Its rules are reused exactly as they are — only the periods change. The old periods stay in its history and are not re-activated.";
        } else {
            setFormulaModalLock(false);
            checkboxes.forEach(cb => { cb.disabled = false; });
            if (saveBtn) { saveBtn.style.display = ""; saveBtn.textContent = "Save Formula"; }
            if (hint) hint.textContent = "Choose the periods this formula applies to. If none are chosen, the formula follows the Effective Month rule (older behaviour).";
        }
    }

    async function saveRevivedFormula() {
        const fId = document.getElementById("fId").value;
        const periodIds = selectedFormulaPeriodIds();
        if (periodIds.length === 0) {
            showToast("Choose at least one period to revive this formula.", "error");
            return;
        }
        try {
            const res = await fetch(`${API_BASE}/formulas/${fId}/revive`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ period_ids: periodIds })
            });
            if (res.status === 401 || res.status === 403) { window.location.href = '/auth/login'; return; }
            if (res.ok) {
                showToast("Formula revived with its new periods.", "success");
                closeFormulasModal();
                loadDepartmentKPIs();
            } else {
                const err = await res.json().catch(() => ({}));
                showToast(err.detail || "The formula could not be revived.", "error");
            }
        } catch (err) { showToast("System connectivity error.", "error"); }
    }

    async function closeFormula(id, name) {
        const confirmed = await window.appConfirm(
            `"${name}" will stop applying everywhere, including template downloads and calculations. Its rules are kept, and it can be revived later by linking new periods.`,
            { title: "Close this formula?", confirmText: "Close formula" }
        );
        if (!confirmed) return;
        try {
            const res = await fetch(`${API_BASE}/formulas/${id}/close`, { method: "POST" });
            if (res.status === 401 || res.status === 403) { window.location.href = '/auth/login'; return; }
            if (res.ok) {
                showToast("Formula closed. Its rules are kept for later reuse.", "success");
                loadDepartmentKPIs();
            } else {
                const err = await res.json().catch(() => ({}));
                showToast(err.detail || "The formula could not be closed.", "error");
            }
        } catch (err) { showToast("System connectivity error.", "error"); }
    }

    // The pre-close warning / closed notifications send the Super
    // Admin here with ?formula=<name>: land them on that formula's
    // period linking — the revive form when it already closed, the
    // edit form (picker inside) while it is still open.
    function openFormulaFromQuery() {
        const name = new URLSearchParams(window.location.search).get("formula");
        if (!name) return;
        const formula = (lastFormulas || []).find(f => f.name === name);
        if (!formula) {
            showToast("That formula could not be found.", "error");
            return;
        }
        if (formula.is_closed) {
            openReviveFormula(encodeFormula(formula));
            showToast("This formula is closed. Choose new period(s) to use it again.", "success");
        } else {
            editFormula(encodeFormula(formula));
            showToast("Link the next period under 'Applies to Periods', then save.", "success");
        }
    }

    async function loadDepartmentKPIs() {
        const container = document.getElementById("formulaCardsContainer");
        if (!container) {
            console.error("KPI formula cards container not found.");
            return;
        }
        let rendered = false;
        try {
            const formRes = await fetch(`${API_BASE}/formulas`);
            // 🛡️ AUTH FIX
            if (formRes.status === 401 || formRes.status === 403) {
                container.innerHTML = '<div class="col-span-full py-12 text-center text-red-600" role="alert">Your session has expired. Redirecting to sign in.</div>';
                rendered = true;
                window.location.href = '/auth/login';
                return;
            }
            if (!formRes.ok) throw new Error(`Formula request failed (${formRes.status})`);

            const formulas = await formRes.json();
            if (!Array.isArray(formulas)) throw new Error("Formula response must be an array.");
            lastFormulas = formulas;
            setFormulaCount(formulas.length);
            container.innerHTML = "";

            if(formulas.length === 0) {
                container.innerHTML = `
                    <div class="col-span-full py-20 text-center text-slate-500 bg-white rounded-3xl border border-dashed border-slate-300 flex flex-col items-center kg-empty-card">
                        <div class="bg-slate-50 p-4 rounded-full ring-1 ring-slate-200 mb-4 shadow-inner kg-empty-icon">
                            <svg class="w-10 h-10 text-slate-400" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a2 2 0 01.293.707V19a2 2 0 01-2 2z"></path></svg>
                        </div>
                        <h3 class="text-xl font-extrabold text-slate-800">No Formulas Configured</h3>
                        <p class="text-sm mt-1">Click "Create Formula" to build the first evaluation matrix.</p>
                        <button type="button" onclick="openFormulasModal()" class="kg-empty-cta kg-button">Create Formula</button>
                    </div>`;
                rendered = true;
                return;
            }

            formulas.forEach((formula, index) => {
                let statusBadge = '';
                let menuItems = '';

                // 🌟 BUG FIX & SECURITY FIX: XSS Protection / Single Quote Escape for JSON passing
                const encodedFormula = encodeURIComponent(JSON.stringify(formula)).replaceAll("'", "%27");
                const editActionLabel = ["ACTIVE", "APPROVED", "ARCHIVED"].includes(formula.status)
                    ? "Edit / Create Version"
                    : "Edit Settings";
                menuItems += `<button type="button" data-formula-edit="${escapeHTML(encodedFormula)}" class="w-full text-left px-5 py-3 text-sm font-semibold text-slate-700 hover:text-blue-700 hover:bg-blue-50 border-b border-slate-100 transition-colors">${editActionLabel}</button>`;
                menuItems += `<button type="button" data-score-preview="${escapeHTML(encodedFormula)}" class="w-full text-left px-5 py-3 text-sm font-semibold text-slate-700 hover:text-blue-700 hover:bg-blue-50 border-b border-slate-100 transition-colors">🧮 စမ်းတွက်ကြည့် (Score Preview)</button>`;

                if(formula.status === 'DRAFT') {
                    statusBadge = `<span class="bg-slate-100 text-slate-600 ring-slate-200/60 px-3 py-1.5 rounded-lg text-[9px] sm:text-[10px] font-black uppercase tracking-wider ring-1 inset-ring shadow-sm">Draft V${formula.version}</span>`;
                    menuItems += `<button type="button" data-workflow-action="submit" data-formula-id="${escapeHTML(formula.id)}" class="w-full text-left px-5 py-3 text-sm font-semibold text-blue-700 hover:bg-blue-50 transition-colors">Submit for Review</button>`;
                } else if(formula.status === 'REVIEW') {
                    statusBadge = `<span class="bg-amber-50 text-amber-700 ring-amber-200 px-3 py-1.5 rounded-lg text-[9px] sm:text-[10px] font-black uppercase tracking-wider ring-1 inset-ring shadow-sm">In Review</span>`;
                    menuItems += `
                        <button type="button" data-workflow-action="approve" data-formula-id="${escapeHTML(formula.id)}" class="w-full text-left px-5 py-3 text-sm font-bold text-emerald-700 hover:bg-emerald-50 transition-colors">Approve Formula</button>
                        <button type="button" data-workflow-action="reject" data-formula-id="${escapeHTML(formula.id)}" class="w-full text-left px-5 py-3 text-sm font-bold text-red-600 hover:bg-red-50 border-t border-slate-100 transition-colors">Reject</button>
                    `;
                } else if(formula.status === 'APPROVED') {
                    statusBadge = `<span class="bg-emerald-50 text-emerald-700 ring-emerald-200 px-3 py-1.5 rounded-lg text-[9px] sm:text-[10px] font-black uppercase tracking-wider ring-1 inset-ring shadow-sm">Approved</span>`;
                    menuItems += `<button type="button" data-workflow-action="activate" data-formula-id="${escapeHTML(formula.id)}" class="w-full text-left px-5 py-3 text-sm font-bold text-blue-700 hover:bg-blue-50 transition-colors">Activate Now</button>`;
                } else if(formula.status === 'ACTIVE') {
                    statusBadge = `<span class="bg-blue-50 text-blue-700 ring-blue-200 px-3 py-1.5 rounded-lg text-[9px] sm:text-[10px] font-black uppercase tracking-wider ring-1 inset-ring shadow-sm">Active V${formula.version}</span>`;
                    menuItems += `<button type="button" data-workflow-action="archive" data-formula-id="${escapeHTML(formula.id)}" class="w-full text-left px-5 py-3 text-sm font-semibold text-slate-700 hover:bg-slate-50 transition-colors">Archive Formula</button>`;
                } else {
                    statusBadge = `<span class="bg-slate-50 text-slate-400 ring-slate-200 px-3 py-1.5 rounded-lg text-[9px] sm:text-[10px] font-black uppercase tracking-wider ring-1 inset-ring shadow-sm">Archived</span>`;
                    menuItems += `<button type="button" data-workflow-action="activate" data-formula-id="${escapeHTML(formula.id)}" class="w-full text-left px-5 py-3 text-sm font-bold text-blue-700 hover:bg-blue-50 transition-colors">Restore (Activate)</button>`;
                }
                if (formula.is_closed) {
                    menuItems = `
                        <button type="button" data-view-formula="${escapeHTML(encodedFormula)}" class="w-full text-left px-5 py-3 text-sm font-semibold text-slate-700 hover:text-blue-700 hover:bg-blue-50 border-b border-slate-100 transition-colors">View Rules</button>
                        <button type="button" data-revive-formula="${escapeHTML(encodedFormula)}" class="w-full text-left px-5 py-3 text-sm font-bold text-emerald-700 hover:bg-emerald-50 transition-colors">Use Again — Link New Periods</button>`;
                } else {
                    menuItems += `<button type="button" data-close-formula="${escapeHTML(formula.id)}" data-formula-name="${escapeHTML(formula.name)}" class="w-full text-left px-5 py-3 text-sm font-semibold text-slate-700 hover:bg-slate-50 border-t border-slate-100 transition-colors">Close Formula</button>`;
                    menuItems += `<button type="button" data-delete-formula="${escapeHTML(formula.id)}" class="w-full text-left px-5 py-3 text-sm font-semibold text-red-600 hover:bg-red-50 border-t border-slate-100 transition-colors">Delete Formula</button>`;
                }

                // Lifecycle badge (period links / closure), shown next
                // to the workflow status badge.
                let lifecycleBadge = '';
                let lifecycleNote = '';
                if (formula.is_closed) {
                    const closedDate = formatYangonDate(formula.closed_at);
                    lifecycleBadge = `<span class="bg-red-50 text-red-700 ring-red-200 px-3 py-1.5 rounded-lg text-[9px] sm:text-[10px] font-black uppercase tracking-wider ring-1 inset-ring shadow-sm">Closed${closedDate ? ` · ${escapeHTML(closedDate)}` : ''}</span>`;
                    lifecycleNote = `<p class="text-[11px] sm:text-xs text-red-600 font-semibold mb-4 sm:mb-5 -mt-2">Closed — not used in template downloads or calculations. Its rules are kept and can be reused.</p>`;
                } else if (formula.lifecycle_status === 'linked') {
                    const count = (formula.period_ids || []).length;
                    lifecycleBadge = `<span class="bg-emerald-50 text-emerald-700 ring-emerald-200 px-3 py-1.5 rounded-lg text-[9px] sm:text-[10px] font-black uppercase tracking-wider ring-1 inset-ring shadow-sm">Linked · ${count} period${count === 1 ? '' : 's'}</span>`;
                } else if (formula.lifecycle_status === 'unlinked') {
                    lifecycleBadge = `<span class="bg-amber-50 text-amber-700 ring-amber-200 px-3 py-1.5 rounded-lg text-[9px] sm:text-[10px] font-black uppercase tracking-wider ring-1 inset-ring shadow-sm">No periods linked</span>`;
                    lifecycleNote = `<p class="text-[11px] sm:text-xs text-amber-600 font-semibold mb-4 sm:mb-5 -mt-2">Not linked to any period right now — it does not apply anywhere until periods are linked.</p>`;
                } else {
                    lifecycleBadge = `<span class="bg-slate-100 text-slate-500 ring-slate-200 px-3 py-1.5 rounded-lg text-[9px] sm:text-[10px] font-black uppercase tracking-wider ring-1 inset-ring shadow-sm">Effective-month rule</span>`;
                }

                const isActiveStyle = formula.status === 'ACTIVE' ? 'border-blue-300 shadow-lg ring-4 ring-blue-50 scale-[1.01]' : 'border-slate-200 shadow-sm hover:shadow-md hover:-translate-y-1';
                const regionText = formula.region_town ? escapeHTML(formula.region_town) : 'All Regions';
                const posName = formula.position_name ? escapeHTML(formula.position_name) : 'All Positions';

                const categoryListHtml = (formula.categories || []).map(c => `
                    <div class="text-[10px] sm:text-xs kg-formula-category-row">
                        <span class="text-slate-700 font-semibold kg-formula-category-name" title="${escapeHTML(c.name)}">${escapeHTML(c.name)}</span>
                        <span class="text-blue-900 bg-blue-50 ring-1 ring-blue-100/50 kg-formula-category-weight">${(c.weight*100).toFixed(0)}%</span>
                    </div>
                `).join('');

                container.innerHTML += `
                    <div class="bg-white rounded-3xl border ${isActiveStyle} p-5 sm:p-7 flex flex-col h-full transition-all duration-300 animate-fade-in-up kg-formula-card">
                        <div class="flex justify-between items-start mb-4 sm:mb-5">
                            <div class="pr-2 w-full">
                                <h3 class="text-base sm:text-lg font-black text-slate-900 truncate mb-2 sm:mb-3" title="${escapeHTML(formula.name)}">${escapeHTML(formula.name)}</h3>
                                <div class="flex flex-wrap gap-1.5 sm:gap-2">
                                    <span class="text-[8px] sm:text-[9px] font-extrabold tracking-widest uppercase bg-blue-50 text-blue-700 border border-blue-100/50 px-2 py-1 rounded-md shadow-sm">${posName}</span>
                                    <span class="text-[8px] sm:text-[9px] font-extrabold tracking-widest uppercase bg-slate-50 text-slate-600 border border-slate-200/60 px-2 py-1 rounded-md shadow-sm">${regionText}</span>
                                    <span class="text-[8px] sm:text-[9px] font-extrabold tracking-widest uppercase bg-purple-50 text-purple-700 border border-purple-100/50 px-2 py-1 rounded-md shadow-sm">${escapeHTML(formula.user_level)}</span>
                                </div>
                            </div>
                        </div>

                        <div class="flex flex-wrap justify-end gap-1.5 sm:gap-2 mb-4 sm:mb-5">
                            ${statusBadge}
                            ${lifecycleBadge}
                        </div>
                        ${lifecycleNote}

                        <div class="flex-1 text-xs sm:text-sm mb-5 sm:mb-6 bg-slate-50/50 p-4 sm:p-5 rounded-2xl border border-slate-100 shadow-inner">
                            <p class="text-[9px] sm:text-[10px] font-black text-slate-400 mb-2 sm:mb-3 uppercase tracking-widest">Weight Distribution</p>
                            ${categoryListHtml || '<p class="text-xs text-slate-400 font-medium">No parameters defined</p>'}
                        </div>

                        <div class="pt-4 sm:pt-5 border-t border-slate-100 flex justify-end items-center shrink-0 kg-formula-actions">
                            <div class="relative kg-action-menu-wrapper">
                                <button type="button" data-action-menu-toggle aria-expanded="false" aria-controls="formula-action-menu-${escapeHTML(formula.id)}" class="text-blue-700 bg-blue-50 hover:bg-blue-100 px-4 sm:px-5 py-2 sm:py-2.5 rounded-xl border border-blue-100 text-[10px] sm:text-xs font-black uppercase tracking-wider transition-all shadow-sm flex items-center gap-2">
                                    Actions <svg class="w-3 h-3 sm:w-4 sm:h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 9l-7 7-7-7"></path></svg>
                                </button>
                                <div id="formula-action-menu-${escapeHTML(formula.id)}" class="kg-action-menu w-48 sm:w-56 bg-white border border-slate-100 rounded-2xl shadow-xl overflow-hidden divide-y divide-slate-50" hidden>
                                    ${menuItems}
                                </div>
                            </div>
                        </div>
                    </div>
                `;
            });
            rendered = true;
        } catch (err) {
            console.error("Failed to load KPI formulas:", err);
            container.innerHTML = `
                <div class="col-span-full py-12 text-center text-slate-600 bg-white rounded-3xl border border-slate-200" role="alert">
                    <p class="font-bold">Unable to load formula cards.</p>
                    <p class="text-sm mt-1">Please try again.</p>
                    <button type="button" class="mt-4 px-4 py-2 rounded-lg bg-blue-700 text-white" onclick="loadDepartmentKPIs()">Retry</button>
                </div>`;
            rendered = true;
        } finally {
            if (!rendered) {
                container.innerHTML = '<div class="col-span-full py-12 text-center text-slate-600" role="status">Unable to load formula cards.</div>';
            }
        }
    }

    async function workflowAction(id, action) {
        try {
            const workflowActions = new Set(["submit", "approve", "reject", "activate", "archive"]);
            if (!workflowActions.has(action)) {
                showToast("Unsupported formula workflow action.", "error");
                return;
            }

            const res = await fetch(`${API_BASE}/formulas/${id}/${action}`, { method: "POST" });
            // 🛡️ AUTH FIX
            if (res.status === 401 || res.status === 403) { window.location.href = '/auth/login'; return; }

            if(res.ok) {
                showToast(`Formula state successfully changed.`, "success");
                loadDepartmentKPIs();
            }
            else showToast("Action rejected by system policy.", "error");
        } catch(err) {
            console.error("Formula workflow action failed:", err);
            showToast("Unable to change formula state.", "error");
        }
    }

    async function deleteFormula(id) {
        if(!(await window.appConfirm("Permanent deletion cannot be undone.", { title: "Delete KPI record?", confirmText: "Delete", destructive: true }))) return;
        try {
            const res = await fetch(`${API_BASE}/formulas/${id}`, { method: "DELETE" });
            // 🛡️ AUTH FIX
            if (res.status === 401 || res.status === 403) { window.location.href = '/auth/login'; return; }

            if(res.ok) {
                showToast("Formula permanently deleted.", "success");
                loadDepartmentKPIs();
            }
            else { showToast("Failed to delete.", "error"); }
        } catch(err) { console.error(err); }
    }

    // FORMULA BUILDER MODAL LOGIC
    async function loadPositionsForDepartment(deptId, selectedPositionName = null) {
        const posSelect = document.getElementById("fPosition");
        if (!posSelect) {
            console.error("KPI position selector not found.");
            return;
        }
        posSelect.innerHTML = '<option value="">-- Loading... --</option>';
        if(!deptId) {
            posSelect.innerHTML = '<option value="">-- Select Position --</option>';
            return;
        }
        try {
            const res = await fetch(`/api/v1/positions/department/${deptId}`);
            // 🛡️ AUTH FIX
            if (res.status === 401 || res.status === 403) { window.location.href = '/auth/login'; return; }

            if (res.ok) {
                const positions = await res.json();
                posSelect.innerHTML = '<option value="">-- Select Position --</option>';
                positions.forEach(p => {
                    const isSelected = (p.name === selectedPositionName) ? 'selected' : '';
                    posSelect.innerHTML += `<option value="${escapeHTML(p.name)}" ${isSelected}>${escapeHTML(p.name)}</option>`;
                });
            }
        } catch(e) { posSelect.innerHTML = '<option value="">-- Error loading --</option>'; }
    }

    // Period readiness card: with/without formula counts + the
    // no-formula employee list (GET /periods/{id}/readiness).
    async function initPeriodReadiness() {
        const select = document.getElementById('readinessPeriodSelect');
        const body = document.getElementById('readinessBody');
        if (!select || !body) return;
        try {
            const res = await fetch(`${API_BASE}/periods?skip=0&limit=100`);
            const periods = res.ok ? await res.json() : [];
            (Array.isArray(periods) ? periods : []).forEach(p => {
                const option = document.createElement('option');
                option.value = p.id;
                option.textContent = `${p.label || p.name || p.id} (${p.status || ''})`;
                select.appendChild(option);
            });
        } catch (err) { /* card stays with the hint text */ }

        select.addEventListener('change', async () => {
            const periodId = select.value;
            if (!periodId) return;
            body.innerHTML = '<p class="text-xs font-bold text-slate-500">စစ်နေတယ်…</p>';
            try {
                const res = await fetch(`${API_BASE}/periods/${periodId}/readiness`);
                if (!res.ok) throw new Error(await window.readServerError(res));
                const data = await res.json();
                const pct = Number(data.readiness_percent || 0);
                const missing = Array.isArray(data.missing_employees) ? data.missing_employees : [];
                const missingHtml = missing.length
                    ? `<p class="text-xs sm:text-sm font-black text-red-700 mt-3 mb-1.5">⚠️ Formula မရသေးတဲ့ ဝန်ထမ်း ${missing.length} ယောက်</p>
                       <ul class="text-xs sm:text-sm font-semibold text-slate-700 space-y-1">${missing.map(m => `<li>• ${escapeHTML(m.name || m.user_id)}</li>`).join('')}</ul>`
                    : '<p class="text-xs sm:text-sm font-black text-emerald-700 mt-3">🎉 ဝန်ထမ်းအားလုံး formula ရပြီးသားပါ။</p>';
                body.innerHTML = `
                    <div class="flex flex-wrap items-center gap-2 sm:gap-3 text-xs sm:text-sm font-bold">
                        <span class="bg-blue-50 text-blue-800 border border-blue-100 rounded-lg px-2.5 py-1.5">စုစုပေါင်း ${data.total_employees} ယောက်</span>
                        <span class="bg-emerald-50 text-emerald-700 border border-emerald-100 rounded-lg px-2.5 py-1.5">✅ Formula ရပြီး ${data.with_formula}</span>
                        <span class="bg-red-50 text-red-700 border border-red-100 rounded-lg px-2.5 py-1.5">⚠️ မရသေး ${data.without_formula}</span>
                        <span class="text-base sm:text-lg font-black ${pct >= 100 ? 'text-emerald-700' : 'text-amber-700'}">${pct}% အသင့်ဖြစ်</span>
                    </div>
                    <div class="h-2.5 bg-slate-100 rounded-full mt-3 overflow-hidden">
                        <div class="h-full ${pct >= 100 ? 'bg-emerald-500' : 'bg-amber-500'} rounded-full" data-readiness-bar></div>
                    </div>
                    ${missingHtml}`;
                const bar = body.querySelector('[data-readiness-bar]');
                if (bar) bar.style.width = `${Math.min(100, Math.max(0, pct))}%`;
            } catch (err) {
                body.innerHTML = `<p class="text-xs font-bold text-red-600">${escapeHTML(window.displayErrorText ? window.displayErrorText(err) : 'စစ်လို့ မရပါ။')}</p>`;
            }
        });
    }


    // Score Preview / Simulator: sample inputs -> engine score,
    // nothing saved (POST /formulas/{id}/score-preview).
    function openScorePreview(encodedFormula) {
        let formula;
        try { formula = JSON.parse(decodeURIComponent(encodedFormula)); }
        catch { return; }
        document.getElementById('scorePreviewModal')?.remove();

        const inputRows = (formula.categories || []).map(cat => {
            const metrics = Array.isArray(cat.deductions) ? cat.deductions : [];
            const fields = cat.evaluation_type === 'TARGET' || !metrics.length
                ? [{ name: cat.name, label: cat.evaluation_type === 'TARGET' ? 'ရရှိတန်ဖိုး (Actual)' : 'တန်ဖိုး' }]
                : metrics.map(m => ({ name: m.name, label: m.name }));
            return `<div class="border border-slate-100 rounded-xl p-3 sm:p-4 bg-slate-50/60">
                <p class="text-xs sm:text-sm font-black text-slate-800 mb-2">${escapeHTML(cat.name)} <span class="text-blue-700">(${(Number(cat.weight || 0) * 100).toFixed(0)}%)</span></p>
                <div class="grid grid-cols-1 sm:grid-cols-2 gap-2">
                    ${fields.map(f => `<label class="block">
                        <span class="block text-[10px] sm:text-xs font-bold text-slate-600 mb-1">${escapeHTML(f.label)}</span>
                        <input type="text" inputmode="decimal" autocomplete="off" data-preview-input="${escapeHTML(f.name)}" placeholder="0" class="w-full bg-white border border-slate-300 p-2 sm:p-2.5 rounded-lg text-xs sm:text-sm font-semibold focus:outline-none focus:ring-2 focus:ring-blue-500/20">
                    </label>`).join('')}
                </div>
            </div>`;
        }).join('');

        const modal = document.createElement('div');
        modal.id = 'scorePreviewModal';
        modal.className = 'fixed inset-0 z-50 flex items-center justify-center app-modal-backdrop p-2 sm:p-4';
        modal.innerHTML = `<div class="bg-white rounded-2xl w-full max-w-lg shadow-2xl p-4 sm:p-6 flex flex-col max-h-[95vh]">
            <div class="flex justify-between items-center mb-1">
                <h3 class="text-base sm:text-lg font-extrabold text-blue-950">🧮 စမ်းတွက်ကြည့် — ${escapeHTML(formula.name)}</h3>
                <button type="button" data-preview-close class="text-slate-400 hover:text-red-500 bg-slate-50 p-1.5 rounded-full" aria-label="Close">✕</button>
            </div>
            <p class="text-[11px] sm:text-xs text-slate-500 font-semibold mb-3">နမူနာ တန်ဖိုးတွေ ထည့်ပြီး အမှတ် စမ်းတွက်တာ — ဘာမှ မသိမ်းပါဘူး။</p>
            <div class="overflow-y-auto custom-scrollbar flex-1 space-y-2 sm:space-y-3 pr-1">${inputRows || '<p class="text-sm text-slate-500">Category မရှိသေးပါ။</p>'}</div>
            <div id="scorePreviewResult" class="mt-3"></div>
            <div class="flex justify-end gap-2 mt-4 shrink-0">
                <button type="button" data-preview-close class="px-4 py-2 text-xs sm:text-sm font-bold text-slate-600 bg-white border border-slate-200 rounded-xl">ပိတ်မယ်</button>
                <button type="button" id="scorePreviewRun" class="px-5 py-2 bg-blue-950 hover:bg-blue-900 text-white rounded-xl text-xs sm:text-sm font-bold shadow-md">တွက်ကြည့်</button>
            </div>
        </div>`;
        document.body.appendChild(modal);

        modal.querySelectorAll('[data-preview-close]').forEach(btn =>
            btn.addEventListener('click', () => modal.remove()));
        modal.addEventListener('input', event => {
            const input = event.target.closest?.('[data-preview-input]');
            if (input) input.value = normalizeBuilderNumber(input.value);
        });
        modal.querySelector('#scorePreviewRun').addEventListener('click', async () => {
            const inputs = {};
            modal.querySelectorAll('[data-preview-input]').forEach(input => {
                const value = Number.parseFloat(input.value);
                if (Number.isFinite(value)) inputs[input.dataset.previewInput] = value;
            });
            const resultEl = modal.querySelector('#scorePreviewResult');
            resultEl.innerHTML = '<p class="text-xs font-bold text-slate-500">တွက်နေတယ်…</p>';
            try {
                const res = await fetch(`${API_BASE}/formulas/${formula.id}/score-preview`, {
                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ inputs })
                });
                if (!res.ok) throw new Error(await window.readServerError(res));
                const data = await res.json();
                const rows = (data.categories || []).map(c => `<tr class="border-b border-slate-100">
                    <td class="py-1.5 pr-2 font-bold text-slate-800">${escapeHTML(c.category)}</td>
                    <td class="py-1.5 px-2 text-center">${c.score} / ${c.max_score}</td>
                    <td class="py-1.5 px-2 text-center">${(Number(c.weight) * 100).toFixed(0)}%</td>
                    <td class="py-1.5 pl-2 text-right font-bold">${c.weighted}</td>
                </tr>`).join('');
                resultEl.innerHTML = `<div class="border border-blue-100 bg-blue-50/60 rounded-xl p-3 sm:p-4">
                    <table class="w-full text-[11px] sm:text-xs">
                        <thead><tr class="text-slate-500 uppercase tracking-wide">
                            <th class="text-left pb-1.5">Category</th><th class="pb-1.5">အမှတ်</th><th class="pb-1.5">Weight</th><th class="text-right pb-1.5">ရမှတ်</th>
                        </tr></thead>
                        <tbody>${rows}</tbody>
                    </table>
                    <p class="mt-2 text-sm sm:text-base font-black text-blue-950">စုစုပေါင်း ${data.total_score} / ${data.max_total} = ${data.percentage}%</p>
                </div>`;
            } catch (err) {
                resultEl.innerHTML = `<p class="text-xs font-bold text-red-600">${escapeHTML(window.displayErrorText ? window.displayErrorText(err) : 'တွက်လို့ မရပါ။')}</p>`;
            }
        });
    }

    function openFormulasModal() {
        document.getElementById("periodForm")?.reset();
        const modal = document.getElementById("formulasModal");
        const content = document.getElementById("formulasModalContent");
        if (!modal || !content) {
            console.error("KPI formula modal is missing required elements.");
            return;
        }
        modal.classList.remove("hidden");
        void modal.offsetWidth;
        modal.classList.remove("opacity-0");
        content.classList.remove("scale-95");
        content.classList.add("scale-100");
        window.SharedDialog && window.SharedDialog.open(modal, closeFormulasModal);

        document.getElementById("fId").value = "";
        document.getElementById("fName").value = "";
        document.getElementById("fEffectiveMonth").value = "";
        document.getElementById("fRegionTown").value = "";
        document.getElementById("fDepartment").value = "";
        document.getElementById("fPosition").innerHTML = '<option value="">-- Select Position --</option>';
        document.getElementById("fLevel").value = "";
        document.getElementById("fIsActive").checked = true;
        document.getElementById("modalTitle").innerText = "Enterprise Formula Builder";

        document.getElementById("categoriesContainer").innerHTML = "";
        categoryIndex = 0;
        deductionIndex = 0;
        updateTotalWeightIndicator();
        addCategory();

        formulaModalMode = "edit";
        applyFormulaModalMode();
        loadFormulaPeriods([]);
    }

    async function fillFormulaModal(f) {

        document.getElementById("fId").value = f.id;
        document.getElementById("fName").value = f.name || "";
        document.getElementById("fRegionTown").value = f.region_town || "";
        document.getElementById("fLevel").value = f.user_level || "";
        document.getElementById("fIsActive").checked = f.is_active !== undefined ? f.is_active : (f.status === 'ACTIVE');
        document.getElementById("modalTitle").innerText = "Edit Enterprise Formula";

        document.getElementById("fDepartment").value = f.department_id || "";
        await loadPositionsForDepartment(f.department_id, f.position_name);
        // The old edit flow never filled the effective month; the
        // form must show the formula's real value.
        const monthInput = document.getElementById("fEffectiveMonth");
        if (monthInput) monthInput.value = f.effective_month || "";

        document.getElementById("categoriesContainer").innerHTML = "";
        categoryIndex = 0;
        deductionIndex = 0;

        if (f.categories && f.categories.length > 0) {
            f.categories.forEach(cat => addCategory(cat));
        } else {
            addCategory();
        }
        updateTotalWeightIndicator();

        const modal = document.getElementById("formulasModal");
        const content = document.getElementById("formulasModalContent");
        modal.classList.remove("hidden");
        void modal.offsetWidth;
        modal.classList.remove("opacity-0");
        content.classList.remove("scale-95");
        content.classList.add("scale-100");
    }

    async function editFormula(encodedData) {
        formulaModalMode = "edit";
        const f = JSON.parse(decodeURIComponent(encodedData));
        await fillFormulaModal(f);
        applyFormulaModalMode();
        loadFormulaPeriods(f.period_ids || []);
    }

    async function openReviveFormula(encodedData) {
        formulaModalMode = "revive";
        const f = JSON.parse(decodeURIComponent(encodedData));
        await fillFormulaModal(f);
        document.getElementById("modalTitle").innerText = "Use Formula Again";
        applyFormulaModalMode();
        // The picker starts EMPTY on purpose: reviving always links
        // fresh periods; the old ones stay in the formula's history.
        loadFormulaPeriods([]);
    }

    async function openViewFormula(encodedData) {
        formulaModalMode = "view";
        const f = JSON.parse(decodeURIComponent(encodedData));
        await fillFormulaModal(f);
        document.getElementById("modalTitle").innerText = "Closed Formula — Rules";
        applyFormulaModalMode();
        loadFormulaPeriods(f.period_ids || []);
    }

    function closeFormulasModal() {
        window.SharedDialog && window.SharedDialog.close(document.getElementById("formulasModal"));
        const modal = document.getElementById("formulasModal");
        const content = document.getElementById("formulasModalContent");
        if (!modal || !content) {
            console.error("KPI formula modal is missing required elements.");
            return;
        }
        modal.classList.add("opacity-0");
        content.classList.remove("scale-100");
        content.classList.add("scale-95");
        setTimeout(() => { modal.classList.add("hidden"); }, 300);
    }

    function handleEvalTypeChange(selectEl) {
        const catBlock = selectEl.closest('.cat-block');
        const metricsSection = catBlock.querySelector('.metrics-section');
        const directionField = catBlock.querySelector('.kg-direction-field');
        if(selectEl.value === 'TARGET') {
            metricsSection.classList.add('hidden');
            directionField?.classList.remove('hidden');
        } else {
            metricsSection.classList.remove('hidden');
            directionField?.classList.add('hidden');
        }
        // kind TARGET <=> evaluation_type TARGET (backend validates):
        // keep the kind select in sync without clobbering a chosen
        // Attendance/Discipline/Custom tag on DEDUCTION.
        const kindSelect = catBlock.querySelector('.cat-kind');
        if (kindSelect && !kindSelect.disabled) {
            if (selectEl.value === 'TARGET') {
                kindSelect.value = 'TARGET';
            } else if (kindSelect.value === 'TARGET') {
                kindSelect.value = 'CUSTOM';
            }
        }
    }

    function handleKindChange(selectEl) {
        const catBlock = selectEl.closest('.cat-block');
        const typeSelect = catBlock.querySelector('.cat-eval-type');
        if (!typeSelect) return;
        const wantedType = selectEl.value === 'TARGET' ? 'TARGET' : 'DEDUCTION';
        if (typeSelect.value !== wantedType) {
            typeSelect.value = wantedType;
            handleEvalTypeChange(typeSelect);
        }
    }

    // Target direction for the Builder. Stored direction wins; otherwise
    // infer from the category's first metric (COUNT -> LOWER, anything
    // else -> HIGHER), mirroring the engine's legacy inference. New
    // categories default to HIGHER. The original stored value rides on
    // the select's data-original so save can tell "unchanged" from
    // "user picked this".
    function inferTargetDirection(catData) {
        const stored = catData && (catData.direction === 'HIGHER' || catData.direction === 'LOWER')
            ? catData.direction
            : null;
        if (stored) return stored;
        const firstMetric = catData && Array.isArray(catData.deductions) ? catData.deductions[0] : null;
        const measureType = String(firstMetric && firstMetric.measure_type ? firstMetric.measure_type : '').toLowerCase();
        return measureType === 'count' ? 'LOWER' : 'HIGHER';
    }

    function isSystemTimelinessCategoryName(name) {
        const normalized = (name || '').trim().toLowerCase();
        return normalized === 'အချိန်မှီမတင်ပြခြင်း' || normalized.includes('အချိန်မှီ') || normalized.includes('အချိန်မီ') || normalized.includes('နောက်ကျ') || normalized.includes('late submission') || normalized.includes('timeliness') || normalized.includes('late');
    }

    // Category-name suggestions for the Formula Builder. The engine only
    // standardizes case/whitespace (see engine_helpers.standardize_key),
    // so a differently-worded name never matches the Excel header: a
    // TARGET category scores 0, a DEDUCTION never deducts. Clicking a
    // suggestion fills the EXACT name, so no typo can creep in.
    // Source: the existing categories endpoint (names already in the
    // system) + seed canonical names. Timeliness names are excluded:
    // that row is system-fixed readonly. Free text still works; the
    // save-time check below only warns, never blocks.
    const SEED_CANONICAL_CATEGORIES = [
        'Attendance, Punctuality & Support',
        'Attendance, Punctuality & Flexibility',
    ];
    let categorySuggestions = null;
    let categorySuggestionsFromServer = false;
    let categorySuggestionsLoading = false;

    function standardizeCategoryName(name) {
        return String(name || '').trim().toLowerCase().replace(/\s+/g, ' ');
    }

    function mergeCategorySuggestions(listed) {
        const seen = new Set();
        const merged = [];
        [...listed, ...SEED_CANONICAL_CATEGORIES].forEach((name) => {
            const clean = String(name || '').trim();
            if (!clean || isSystemTimelinessCategoryName(clean)) return;
            const key = standardizeCategoryName(clean);
            if (seen.has(key)) return;
            seen.add(key);
            merged.push(clean);
        });
        return merged;
    }

    async function loadCategorySuggestions() {
        if (categorySuggestions !== null || categorySuggestionsLoading) return;
        categorySuggestionsLoading = true;
        try {
            const res = await fetch(`${API_BASE}/categories/available`);
            if (res.ok) {
                const data = await res.json();
                categorySuggestionsFromServer = true;
                categorySuggestions = mergeCategorySuggestions(
                    Array.isArray(data.categories) ? data.categories : [],
                );
            } else {
                categorySuggestions = mergeCategorySuggestions([]);
            }
        } catch (error) {
            categorySuggestions = mergeCategorySuggestions([]);
        } finally {
            categorySuggestionsLoading = false;
        }
    }

    function closeCategorySuggestions() {
        document.querySelectorAll('.kg-category-suggest').forEach((el) => el.remove());
    }

    // Suggestion dropdown placement: the box opens below the field by
    // default, but near the bottom of the modal it would cover the
    // field row below it — so it flips above the field when there is
    // not enough room below and more room above. Called right after
    // the box is appended (its height is measurable then).
    function placeSuggestBox(box, field) {
        const panel = field.closest('.kg-modal-body')
            || field.closest('.kg-modal-panel')
            || field.closest('[data-kpi-modal]');
        const panelRect = panel ? panel.getBoundingClientRect() : null;
        const fieldRect = field.getBoundingClientRect();
        const below = panelRect ? panelRect.bottom - fieldRect.bottom : window.innerHeight - fieldRect.bottom;
        const above = panelRect ? fieldRect.top - panelRect.top : fieldRect.top;
        box.classList.toggle('kg-suggest--above', below < box.offsetHeight && above > below);
    }

    function renderCategorySuggestions(input) {
        closeCategorySuggestions();
        if (!categorySuggestions || input.readOnly || input.disabled) return;
        const typed = standardizeCategoryName(input.value);
        const matches = categorySuggestions.filter((name) => {
            const key = standardizeCategoryName(name);
            if (typed && key === typed) return false;
            return !typed || key.includes(typed);
        }).slice(0, 8);
        if (!matches.length) return;
        const field = input.closest('.kg-category-name-field');
        if (!field) return;
        const box = document.createElement('div');
        box.className = 'kg-category-suggest';
        box.setAttribute('role', 'listbox');
        box.innerHTML = matches.map((name) =>
            `<button type="button" class="kg-suggest-chip" role="option" data-suggest-name="${escapeHTML(name)}">${escapeHTML(name)}</button>`,
        ).join('');
        field.appendChild(box);
        placeSuggestBox(box, field);
    }

    // Rule-name suggestions for the Formula Builder — same exact-match
    // reason as categories (the engine standardizes case/whitespace
    // only, so a differently-worded rule name never matches the Excel
    // header), but CONTEXTUAL: the rules shown are the picked
    // category's own rules. The endpoint groups rules by category and
    // is fetched ONCE (see the loader guard); render reads the
    // enclosing category's name live, so a renamed category re-contexts
    // the chips without a refetch. No matching group → no chips (free
    // text still works). Timeliness needs no special case: the endpoint
    // excludes Timeliness groups, so its metrics get no chips.
    let ruleSuggestions = null;
    let ruleSuggestionsFromServer = false;
    let ruleSuggestionsLoading = false;

    function buildRuleGroupMap(groups) {
        const map = new Map();
        (Array.isArray(groups) ? groups : []).forEach((group) => {
            const category = String(group && group.category ? group.category : '').trim();
            if (!category) return;
            const key = standardizeCategoryName(category);
            if (map.has(key)) return;
            const seen = new Set();
            const rules = [];
            (Array.isArray(group.rules) ? group.rules : []).forEach((name) => {
                const clean = String(name || '').trim();
                if (!clean) return;
                const ruleKey = standardizeCategoryName(clean);
                if (seen.has(ruleKey)) return;
                seen.add(ruleKey);
                rules.push(clean);
            });
            map.set(key, rules);
        });
        return map;
    }

    async function loadRuleSuggestions() {
        if (ruleSuggestions !== null || ruleSuggestionsLoading) return;
        ruleSuggestionsLoading = true;
        try {
            const res = await fetch(`${API_BASE}/rules/available`);
            if (res.ok) {
                const data = await res.json();
                ruleSuggestionsFromServer = true;
                ruleSuggestions = buildRuleGroupMap(Array.isArray(data.groups) ? data.groups : []);
            } else {
                ruleSuggestions = new Map();
            }
        } catch (error) {
            ruleSuggestions = new Map();
        } finally {
            ruleSuggestionsLoading = false;
        }
    }

    function rulesForCategory(categoryName) {
        if (!ruleSuggestions) return [];
        return ruleSuggestions.get(standardizeCategoryName(categoryName)) || [];
    }

    function closeRuleSuggestions() {
        document.querySelectorAll('.kg-rule-suggest').forEach((el) => el.remove());
    }

    function renderRuleSuggestions(input) {
        closeRuleSuggestions();
        if (!ruleSuggestions || input.readOnly || input.disabled) return;
        const catBlock = input.closest('.cat-block');
        const catName = catBlock?.querySelector('.cat-name')?.value || '';
        const rules = rulesForCategory(catName);
        if (!rules.length) return;
        const typed = standardizeCategoryName(input.value);
        const matches = rules.filter((name) => {
            const key = standardizeCategoryName(name);
            if (typed && key === typed) return false;
            return !typed || key.includes(typed);
        }).slice(0, 8);
        if (!matches.length) return;
        const field = input.closest('.kg-metric-name-field');
        if (!field) return;
        // Focus left the category field — its dropdown is stale now.
        closeCategorySuggestions();
        const box = document.createElement('div');
        box.className = 'kg-rule-suggest';
        box.setAttribute('role', 'listbox');
        box.innerHTML = matches.map((name) =>
            `<button type="button" class="kg-suggest-chip" role="option" data-suggest-name="${escapeHTML(name)}">${escapeHTML(name)}</button>`,
        ).join('');
        field.appendChild(box);
        placeSuggestBox(box, field);
    }

    function addCategory(catData = null) {
        categoryIndex++;
        const cId = `cat_block_${categoryIndex}`;
        const rawName = catData && catData.name ? catData.name : "";
        const isTimeliness = isSystemTimelinessCategoryName(rawName);
        const nameVal = escapeHTML(isTimeliness ? 'အချိန်မှီမတင်ပြခြင်း' : rawName);
        const weightVal = catData && catData.weight ? (Number.parseFloat(catData.weight) * 100).toFixed(0) : "";
        const typeVal = catData && catData.evaluation_type ? escapeHTML(catData.evaluation_type) : "DEDUCTION";

        const removeButtonHtml = isTimeliness ? '' : `
            <button type="button" data-remove-category class="text-slate-400 hover:text-red-500 hover:bg-red-50 p-2 sm:p-2.5 rounded-full transition-colors focus:outline-none kg-icon-button kg-category-remove" title="Remove Category" aria-label="Remove category">
                <svg class="w-4 h-4 sm:w-5 sm:h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16"></path></svg>
            </button>
        `;
        const nameInputHtml = isTimeliness
            ? `<input type="text" id="cat_name_${cId}" readonly disabled class="cat-name w-full bg-emerald-50 border border-emerald-200 p-3 sm:p-4 rounded-xl text-xs sm:text-sm font-bold text-emerald-900 focus:bg-white focus:ring-2 focus:ring-emerald-500/20 focus:border-emerald-600 focus:outline-none transition-all shadow-inner cursor-not-allowed kg-control" placeholder="System-defined timeliness category" value="အချိန်မှီမတင်ပြခြင်း">`
            : `<input type="text" id="cat_name_${cId}" class="cat-name w-full bg-slate-50 border border-slate-200 p-3 sm:p-4 rounded-xl text-xs sm:text-sm font-bold text-slate-800 focus:bg-white focus:ring-2 focus:ring-blue-500/20 focus:border-blue-600 focus:outline-none transition-all shadow-inner kg-control" placeholder="e.g. Sales Performance" value="${nameVal}">`;
        const nameHintHtml = isTimeliness
            ? ''
            : `<p class="kg-category-hint">ဒီနာမည်က Excel template column ဖြစ်လာမယ် (အကြီး/အသေး + space ကွာတာ ရတယ်)</p>`;
        // Direction selector: TARGET only (DEDUCTION ignores direction).
        // data-original holds the stored direction, or "" when the
        // category has none (legacy or brand-new). data-loaded marks
        // categories rendered from a saved formula, so save can tell a
        // legacy direction-less category (omit) from a brand-new one
        // (send the displayed direction).
        const storedDirection = catData && (catData.direction === 'HIGHER' || catData.direction === 'LOWER')
            ? catData.direction
            : '';
        const directionVal = inferTargetDirection(catData);
        // Kind tag (upload simplification): fixed template columns map
        // by kind, not name. kind TARGET must match evaluation_type
        // TARGET (backend validates), so the two selects stay in sync.
        // Timeliness is system-locked. Stored kind wins; legacy
        // categories without one infer TARGET from the type, else CUSTOM.
        const CATEGORY_KINDS = ['ATTENDANCE', 'DISCIPLINE', 'TARGET', 'CUSTOM'];
        const kindVal = isTimeliness
            ? 'TIMELINESS'
            : (catData && CATEGORY_KINDS.includes(catData.kind)
                ? catData.kind
                : (typeVal === 'TARGET' ? 'TARGET' : 'CUSTOM'));
        const kindOptionsHtml = isTimeliness
            ? `<option value="TIMELINESS" selected>Timeliness (system)</option>`
            : [['ATTENDANCE', 'Attendance'], ['DISCIPLINE', 'Discipline'], ['TARGET', 'Target'], ['CUSTOM', 'Custom']]
                .map(([value, label]) => `<option value="${value}" ${kindVal === value ? 'selected' : ''}>${label}</option>`)
                .join('');
        const kindFieldHtml = `
            <div class="kg-kind-field mb-5 sm:mb-7">
                <label for="cat_kind_${cId}" class="block text-[10px] sm:text-xs font-black text-slate-700 mb-1.5 sm:mb-2 uppercase tracking-widest">Category Kind</label>
                <select id="cat_kind_${cId}" class="cat-kind w-full md:w-1/2 bg-slate-50 border border-slate-200 p-3 sm:p-4 rounded-xl text-xs sm:text-sm font-bold text-slate-800 focus:bg-white focus:ring-2 focus:ring-blue-500/20 focus:border-blue-600 focus:outline-none transition-all shadow-inner ${isTimeliness ? 'cursor-not-allowed opacity-70' : 'cursor-pointer'} appearance-none kg-control" ${isTimeliness ? 'disabled' : ''}>
                    ${kindOptionsHtml}
                </select>
                <p class="kg-category-hint">Excel template column ကို ဒီ kind နဲ့ ချိတ်တယ် (Attendance / Discipline / Target Actual)</p>
            </div>`;
        const directionFieldHtml = `
            <div class="kg-direction-field mb-5 sm:mb-7 ${typeVal === 'TARGET' ? '' : 'hidden'}">
                <label for="cat_direction_${cId}" class="block text-[10px] sm:text-xs font-black text-slate-700 mb-1.5 sm:mb-2 uppercase tracking-widest">Target direction</label>
                <select id="cat_direction_${cId}" data-original="${storedDirection}" data-loaded="${catData ? '1' : '0'}" class="cat-direction w-full bg-slate-50 border border-slate-200 p-3 sm:p-4 rounded-xl text-xs sm:text-sm font-bold text-slate-800 focus:bg-white focus:ring-2 focus:ring-blue-500/20 focus:border-blue-600 focus:outline-none transition-all shadow-inner cursor-pointer appearance-none kg-control">
                    <option value="HIGHER" ${directionVal === 'HIGHER' ? 'selected' : ''}>Higher is better</option>
                    <option value="LOWER" ${directionVal === 'LOWER' ? 'selected' : ''}>Lower is better</option>
                </select>
            </div>`;

        const html = `
            <div id="${cId}" class="cat-block bg-white border border-slate-200 rounded-2xl sm:rounded-3xl p-4 sm:p-7 shadow-sm relative transition-all hover:border-blue-300 animate-fade-in-up kg-category-card">
                <div class="grid grid-cols-1 md:grid-cols-5 gap-4 sm:gap-6 mb-5 sm:mb-7 kg-category-grid">
                    <div class="md:col-span-2 kg-category-name-field">
                        <label for="cat_name_${cId}" class="block text-[10px] sm:text-xs font-black text-slate-700 mb-1.5 sm:mb-2 uppercase tracking-widest">Category Name <span class="text-red-500">*</span></label>
                        ${nameInputHtml}
                        ${nameHintHtml}
                    </div>

                    <div class="md:col-span-2 kg-category-type-field">
                        <label for="cat_type_${cId}" class="block text-[10px] sm:text-xs font-black text-slate-700 mb-1.5 sm:mb-2 uppercase tracking-widest">Evaluation Type <span class="text-red-500">*</span></label>
                        <select id="cat_type_${cId}" class="cat-eval-type w-full bg-slate-50 border border-slate-200 p-3 sm:p-4 rounded-xl text-xs sm:text-sm font-bold text-slate-800 focus:bg-white focus:ring-2 focus:ring-blue-500/20 focus:border-blue-600 focus:outline-none transition-all shadow-inner cursor-pointer appearance-none kg-control">
                            <option value="DEDUCTION" ${typeVal === 'DEDUCTION' ? 'selected' : ''}>Deduction (Penalty)</option>
                            <option value="TARGET" ${typeVal === 'TARGET' ? 'selected' : ''}>Target (Achievement %)</option>
                        </select>
                    </div>

                    <div class="kg-category-weight-field">
                        <label for="cat_weight_${cId}" class="block text-[10px] sm:text-xs font-bold text-slate-700 mb-1.5 sm:mb-2 uppercase tracking-widest">Weight <span class="text-red-500">*</span></label>
                        <div class="relative kg-weight-input-wrap">
                            <input type="text" inputmode="decimal" autocomplete="off" id="cat_weight_${cId}" class="cat-weight w-full bg-slate-50 border border-slate-200 p-3 sm:p-4 rounded-xl text-xs sm:text-sm font-bold text-slate-800 focus:bg-white focus:ring-2 focus:ring-blue-500/20 focus:border-blue-600 focus:outline-none pr-8 transition-all shadow-inner kg-control kg-weight-input" placeholder="0" value="${weightVal}">
                            <span class="absolute right-3 top-3 sm:top-4 text-xs sm:text-sm font-bold text-slate-400 kg-weight-suffix">%</span>
                        </div>
                    </div>
                    ${removeButtonHtml}
                </div>

                ${kindFieldHtml}

                ${directionFieldHtml}

                <div class="metrics-section bg-slate-50/50 rounded-2xl p-4 sm:p-6 border border-slate-100 ${typeVal === 'TARGET' ? 'hidden' : ''} kg-metrics">
                    <div class="flex flex-col sm:flex-row justify-between items-start sm:items-center mb-4 sm:mb-5 border-b border-slate-200/60 pb-3 sm:pb-4 gap-3 sm:gap-0 kg-subsection-heading">
                        <div class="flex items-center gap-2">
                            <svg class="w-4 h-4 sm:w-5 sm:h-5 text-blue-700" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 11H5m14 0a2 2 0 012 2v6a2 2 0 01-2 2H5a2 2 0 01-2-2v-6a2 2 0 012-2m14 0V9a2 2 0 00-2-2M5 11V9a2 2 0 002-2m0 0V5a2 2 0 012-2h6a2 2 0 012 2v2M7 7h10"></path></svg>
                            <h5 class="text-[10px] sm:text-xs font-black text-slate-900 uppercase tracking-widest">Evaluation Metrics</h5>
                        </div>
                        <button type="button" data-add-deduction class="w-full sm:w-auto text-[10px] sm:text-[11px] bg-white border border-blue-200 text-blue-700 font-extrabold uppercase tracking-wider px-3 sm:px-4 py-2 sm:py-2.5 rounded-xl shadow-sm hover:bg-blue-50 transition-colors flex items-center justify-center gap-1.5 active:scale-95 kg-button">
                            <svg class="w-3 h-3 sm:w-4 sm:h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 4v16m8-8H4"></path></svg> Add Metric
                        </button>
                    </div>
                    <div id="deductions_${cId}" class="space-y-4 kg-metric-list"></div>
                </div>
            </div>
        `;
        document.getElementById("categoriesContainer").insertAdjacentHTML('beforeend', html);
        const categoryBlock = document.getElementById(cId);
        categoryBlock.querySelector("[data-remove-category]")?.addEventListener("click", () => {
            categoryBlock.remove();
            updateTotalWeightIndicator();
        });
        categoryBlock.querySelector(".cat-eval-type").addEventListener("change", event => handleEvalTypeChange(event.currentTarget));
        categoryBlock.querySelector(".cat-kind")?.addEventListener("change", event => handleKindChange(event.currentTarget));
        categoryBlock.querySelector(".cat-weight").addEventListener("input", updateTotalWeightIndicator);
        categoryBlock.querySelector("[data-add-deduction]").addEventListener("click", () => addDeduction(cId));

        if (catData && catData.deductions && catData.deductions.length > 0) {
            catData.deductions.forEach(ded => addDeduction(cId, ded));
        } else {
            addDeduction(cId);
        }
    }

    function handleMetricTypeChange(dedBlockId, newType) {
        const inputName = document.getElementById(`input_name_${dedBlockId}`);
        const rulesContainer = document.getElementById(`rules_${dedBlockId}`);

        if (newType === 'percentage') {
            inputName.placeholder = "e.g. Accuracy, Completion Rate...";
        } else {
            inputName.placeholder = "e.g. Days Late, Absences...";
        }

        rulesContainer.setAttribute('data-type', newType);

        const conditionTexts = rulesContainer.querySelectorAll('.condition-text');
        const valueInputs = rulesContainer.querySelectorAll('.rule-val');
        const unitTexts = rulesContainer.querySelectorAll('.condition-unit');

        conditionTexts.forEach(el => el.innerText = newType === 'percentage' ? 'If percentage is' : 'If count is');
        valueInputs.forEach(el => el.placeholder = newType === 'percentage' ? 'e.g. 95' : 'e.g. 3');
        unitTexts.forEach(el => el.innerText = newType === 'percentage' ? '% , deduct' : 'times, deduct');
    }

    function addDeduction(categoryId, dedData = null) {
        deductionIndex++;
        const dId = `ded_block_${deductionIndex}`;
        const nameVal = dedData && dedData.name ? escapeHTML(dedData.name) : "";
        const typeVal = dedData && dedData.measure_type ? escapeHTML(dedData.measure_type) : "count";

        const html = `
            <div id="${dId}" class="ded-block bg-white border border-slate-200 rounded-2xl p-4 sm:p-6 shadow-sm relative animate-fade-in-up kg-metric-card">
                <div class="kg-metric-controls">
                    <label class="kg-field kg-metric-name-field" for="input_name_${dId}">
                        <span class="kg-metric-label" id="label_name_${dId}">အမှတ်ဖြတ်စည်းမျဉ်း အမည် (Rule Name) <span class="normal-case font-semibold text-blue-500 ml-1">(Excel template column အဖြစ် အလိုအလျောက် ပေါ်မည်)</span></span>
                        <input type="text" id="input_name_${dId}" class="ded-name w-full bg-slate-50 border border-slate-200 p-2.5 sm:p-3 rounded-xl text-xs sm:text-sm font-bold text-slate-800 focus:bg-white focus:ring-2 focus:ring-blue-500/20 focus:border-blue-600 focus:outline-none transition-colors kg-control" placeholder="${typeVal === 'percentage' ? 'e.g. Accuracy...' : 'e.g. Absences...'}" value="${nameVal}">
                        <p class="kg-category-hint">This name becomes the Excel template column</p>
                    </label>
                    <label class="kg-field kg-metric-type-field">
                        <span class="kg-metric-label">Metric Type</span>
                        <span class="relative block">
                        <select aria-label="Metric measurement type" class="ded-type w-full bg-slate-50 border border-slate-200 text-slate-800 p-2.5 sm:p-3 rounded-xl text-xs sm:text-sm font-bold focus:bg-white focus:ring-2 focus:ring-blue-500/20 focus:border-blue-600 focus:outline-none transition-colors appearance-none cursor-pointer kg-control kg-select">
                            <option value="count" ${typeVal === 'count' ? 'selected' : ''}>Occurrences / Count</option>
                            <option value="percentage" ${typeVal === 'percentage' ? 'selected' : ''}>Percentage (%)</option>
                        </select>
                        <span class="pointer-events-none absolute inset-y-0 right-0 flex items-center px-3 sm:px-4 text-slate-400">
                            <svg class="h-3 w-3 sm:h-4 sm:w-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 9l-7 7-7-7"></path></svg>
                        </span>
                        </span>
                    </label>
                    <button type="button" data-remove-metric class="kg-metric-remove kg-icon-button" title="Remove Metric" aria-label="Remove metric">
                        <svg class="w-3 h-3 sm:w-4 sm:h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12"></path></svg>
                    </button>
                </div>

                <div class="bg-blue-50/50 rounded-xl border border-blue-100 p-3 sm:p-5 kg-condition-section">
                    <h6 class="text-[9px] sm:text-[10px] font-black text-blue-800 uppercase tracking-widest mb-3 sm:mb-4 kg-condition-title">Deduction Conditions <span class="normal-case font-semibold text-slate-500">(Subtracts from 5.0 base)</span></h6>
                    <div id="rules_${dId}" class="space-y-2 sm:space-y-3 mb-3 sm:mb-4 kg-condition-list" data-type="${typeVal}"></div>
                    <button type="button" data-add-rule class="text-[10px] sm:text-xs font-bold text-blue-700 hover:text-blue-900 flex items-center gap-1 sm:gap-1.5 transition-colors px-2 sm:px-3 py-1.5 rounded-lg hover:bg-blue-100 w-max kg-button">
                        <svg class="w-3 h-3 sm:w-4 sm:h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 4v16m8-8H4"></path></svg> Add Condition
                    </button>
                </div>
            </div>
        `;
        const category = document.getElementById(`deductions_${categoryId}`);
        category.insertAdjacentHTML('beforeend', html);
        const deduction = document.getElementById(dId);
        deduction.querySelector("[data-remove-metric]").addEventListener("click", () => deduction.remove());
        deduction.querySelector(".ded-type").addEventListener("change", event => {
            handleMetricTypeChange(dId, event.currentTarget.value);
        });
        deduction.querySelector("[data-add-rule]").addEventListener("click", () => addRule(dId));

        if (dedData && dedData.rules && dedData.rules.length > 0) {
            dedData.rules.forEach(rule => addRule(dId, rule));
        } else {
            addRule(dId);
        }
    }

    function addRule(deductionId, ruleData = null) {
        const opVal = ruleData && ruleData.operator ? escapeHTML(ruleData.operator) : '>=';
        const valVal = ruleData && ruleData.value !== undefined ? escapeHTML(ruleData.value) : '';
        const scoreVal = ruleData && ruleData.deduct_score !== undefined ? escapeHTML(ruleData.deduct_score) : '';

        const container = document.getElementById(`rules_${deductionId}`);
        const currentType = container.getAttribute('data-type') || 'count';

        const conditionText = currentType === 'percentage' ? 'If percentage is' : 'If count is';
        const placeholderText = currentType === 'percentage' ? 'e.g. 95' : 'e.g. 3';
        const unitText = currentType === 'percentage' ? '% , deduct' : 'times, deduct';

        const html = `
            <div class="rule-block flex flex-wrap items-center gap-2 sm:gap-3 bg-white border border-slate-200 px-3 sm:px-5 py-2.5 sm:py-3.5 rounded-xl shadow-sm animate-fade-in-up hover:border-blue-300 transition-colors group relative pr-8 kg-condition-row kg-rule-row">
                <span class="condition-text text-[10px] sm:text-xs font-bold text-slate-600">${conditionText}</span>
                <div class="relative">
                    <select aria-label="Condition operator" class="rule-op bg-slate-50 border border-slate-200 py-1.5 sm:py-2 pl-2 sm:pl-4 pr-7 sm:pr-10 text-[10px] sm:text-xs rounded-lg font-black text-blue-900 focus:bg-white focus:outline-none focus:border-blue-500 appearance-none cursor-pointer shadow-inner kg-control kg-select kg-operator">
                        <option value=">=" ${opVal === '>=' ? 'selected' : ''}>>=</option>
                        <option value="<=" ${opVal === '<=' ? 'selected' : ''}><=</option>
                        <option value="==" ${opVal === '==' ? 'selected' : ''}>==</option>
                        <option value=">" ${opVal === '>' ? 'selected' : ''}>></option>
                        <option value="<" ${opVal === '<' ? 'selected' : ''}><</option>
                    </select>
                    <div class="pointer-events-none absolute inset-y-0 right-0 flex items-center px-1.5 sm:px-2 text-blue-700">
                        <svg class="h-2.5 w-2.5 sm:h-3 sm:w-3" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 9l-7 7-7-7"></path></svg>
                    </div>
                </div>
                <input type="text" inputmode="decimal" autocomplete="off" aria-label="Condition threshold" class="rule-val w-16 sm:w-24 bg-slate-50 border border-slate-200 p-1.5 sm:p-2 text-xs sm:text-sm font-black text-center text-slate-800 rounded-lg focus:bg-white focus:outline-none focus:border-blue-500 shadow-inner kg-control kg-rule-number" placeholder="${placeholderText}" value="${valVal}">
                <span class="condition-unit text-[10px] sm:text-xs font-bold text-slate-600">${unitText}</span>
                <input type="text" inputmode="decimal" autocomplete="off" aria-label="Deduction score" class="rule-score w-16 sm:w-24 bg-red-50 border border-red-200 text-red-700 font-black text-center p-1.5 sm:p-2 text-xs sm:text-sm rounded-lg focus:bg-white focus:outline-none focus:border-red-500 shadow-inner kg-control kg-rule-number" placeholder="1.0" value="${scoreVal}">
                <span class="text-[10px] sm:text-xs font-bold text-slate-600 hidden sm:inline">points.</span>
                <button type="button" class="rule-remove text-slate-300 hover:text-red-500 p-1.5 rounded-lg hover:bg-red-50 transition-colors sm:opacity-0 group-hover:opacity-100" title="Remove condition" aria-label="Remove condition">
                    <svg class="w-3.5 h-3.5 sm:w-4 sm:h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16"></path></svg>
                </button>
            </div>
        `;
        container.insertAdjacentHTML('beforeend', html);
        container.lastElementChild.querySelector(".rule-remove").addEventListener("click", event => {
            event.currentTarget.closest(".rule-block").remove();
        });
    }

    function updateTotalWeightIndicator() {
        let total = 0;
        document.querySelectorAll(".cat-weight").forEach(el => {
            if(el.value) total += Number.parseFloat(el.value);
        });

        const ind = document.getElementById("weightTotalIndicator");
        const textSpan = document.getElementById("weightText");
        textSpan.innerText = `${total}%`;

        if (total === 100) {
            ind.className = "w-full md:w-auto text-xs sm:text-sm font-extrabold bg-emerald-50 text-emerald-700 px-4 sm:px-5 py-2 sm:py-2.5 rounded-xl border border-emerald-200 shadow-sm flex items-center justify-center md:justify-start gap-2 transition-colors uppercase tracking-wider";
        } else {
            ind.className = "w-full md:w-auto text-xs sm:text-sm font-extrabold bg-amber-50 text-amber-700 px-4 sm:px-5 py-2 sm:py-2.5 rounded-xl border border-amber-200 shadow-sm flex items-center justify-center md:justify-start gap-2 transition-colors uppercase tracking-wider";
        }
    }

    async function saveFormula() {
        if (formulaModalMode === "view") return;
        if (formulaModalMode === "revive") { await saveRevivedFormula(); return; }
        const payload = {
            name: document.getElementById("fName").value.trim(),
            region_town: document.getElementById("fRegionTown").value.trim() || null,
            department_id: document.getElementById("fDepartment").value,
            position_name: document.getElementById("fPosition").value,
            user_level: document.getElementById("fLevel").value,
            effective_month: document.getElementById("fEffectiveMonth").value || null,
            is_active: document.getElementById("fIsActive").checked,
            scope: "DEPARTMENT",
            categories: []
        };

        if(!payload.name || !payload.department_id || !payload.position_name || !payload.user_level) {
            return showToast("Formula Name, Department, Position, and Level are mandatory fields.", "error");
        }

        let totalWeight = 0;
        let validationError = null;

        const catBlocks = document.querySelectorAll(".cat-block");
        if(catBlocks.length === 0) return showToast("You must add at least one Category.", "error");

        catBlocks.forEach(cat => {
            const cNameElement = cat.querySelector(".cat-name");
            const cName = (cNameElement?.value || '').trim();
            const cWeightRaw = Number.parseFloat(cat.querySelector(".cat-weight").value || 0);
            const cEvalType = cat.querySelector(".cat-eval-type").value;

            const cWeight = cWeightRaw / 100.0;
            totalWeight += cWeightRaw;

            if (isSystemTimelinessCategoryName(cName)) {
                cNameElement.value = 'အချိန်မှီမတင်ပြခြင်း';
            }

            if(!cName || Number.isNaN(cWeightRaw)) { validationError = "All categories must have a valid Name and Weight."; return; }

            const deductions = [];
            cat.querySelectorAll(".ded-block").forEach(ded => {
                const dName = ded.querySelector(".ded-name").value.trim();
                const dType = ded.querySelector(".ded-type").value;

                if(!dName) { validationError = "All metrics must have a valid Name."; return; }

                const rules = [];
                ded.querySelectorAll(".rule-block").forEach(r => {
                    const rOp = r.querySelector(".rule-op").value;
                    const rVal = Number.parseFloat(r.querySelector(".rule-val").value);
                    const rScore = Number.parseFloat(r.querySelector(".rule-score").value);
                    if(Number.isNaN(rVal) || Number.isNaN(rScore)) { validationError = "All conditions and scores must be valid numbers."; return; }
                    rules.push({ operator: rOp, value: rVal, deduct_score: rScore });
                });

                if(rules.length === 0 && cEvalType === 'DEDUCTION') { validationError = "Every metric must have at least one condition rule."; return; }
                if(rules.length > 0) { deductions.push({ name: dName, measure_type: dType, rules: rules }); }
            });

            const kindSelect = cat.querySelector(".cat-kind");
            const cKind = isSystemTimelinessCategoryName(cName)
                ? 'TIMELINESS'
                : (kindSelect ? kindSelect.value : (cEvalType === 'TARGET' ? 'TARGET' : 'CUSTOM'));
            const categoryPayload = {
                name: cName,
                weight: cWeight,
                max_score: 5.0,
                evaluation_type: cEvalType,
                kind: cKind,
                deductions: deductions
            };
            if (cEvalType === 'TARGET') {
                const dirSelect = cat.querySelector(".cat-direction");
                const dirValue = dirSelect ? dirSelect.value : 'HIGHER';
                const dirOriginal = dirSelect ? (dirSelect.dataset.original || '') : '';
                const dirLoaded = dirSelect ? dirSelect.dataset.loaded === '1' : false;
                // Send a direction only when it is a real choice: a stored
                // direction the user changed, or a brand-new category's
                // displayed direction. Omit when a stored direction is
                // unchanged (backend restores it by name) and when a
                // LOADED category never had one: a legacy category stays
                // direction-less through a re-save and the engine keeps
                // inferring (paired backend fix keeps None for stored
                // names without a direction, instead of defaulting HIGHER).
                if ((dirOriginal && dirValue !== dirOriginal) || (!dirOriginal && !dirLoaded)) {
                    categoryPayload.direction = dirValue;
                }
            }
            payload.categories.push(categoryPayload);
        });

        if(validationError) return showToast(validationError, "error");

        // 🌟 1% LATE SUBMISSION VALIDATION RULE 🌟
        let hasLateCategory = false;
        let isWeightValid = false;

        payload.categories.forEach(cat => {
            const catName = String(cat.name || '').trim();
            const normalized = catName.toLowerCase();
            if (isSystemTimelinessCategoryName(catName)) {
                cat.name = 'အချိန်မှီမတင်ပြခြင်း';
                hasLateCategory = true;
                if (Number.parseFloat(cat.weight) >= 0.01 || Number.parseFloat(cat.weight) >= 1) {
                    isWeightValid = true;
                }
            }
        });

        // Validation စစ်ဆေးခြင်း
        if (!hasLateCategory) {
            showToast("Formula တွင် 'အချိန်မှီမတင်ပြခြင်း (Late Submission)' Category မဖြစ်မနေ ပါဝင်ရပါမည်။", "error");
            return;
        }
        if (!isWeightValid) {
            showToast("'အချိန်မှီမတင်ပြခြင်း' Category အတွက် အနည်းဆုံး 1% သတ်မှတ်ပေးရပါမည်။", "error");
            return;
        }
        // 🌟 END OF VALIDATION 🌟

        if(Math.abs(totalWeight - 100) > 0.01) return showToast(`Total category weights must equal exactly 100%. Current: ${totalWeight}%`, "error");

        // Period links ride the same save. If the picker failed to
        // load, omit the field entirely so the server leaves the
        // current links untouched instead of replacing them.
        if (!formulaPeriodsLoadFailed) {
            payload.period_ids = selectedFormulaPeriodIds();
        }

        // Soft warning only, never a block: a name that matches neither
        // the suggestion list nor any known category is a brand-new
        // name: it becomes a new Excel template column (headers are
        // generated from formula names). Warn only when the server
        // list actually loaded, so a failed fetch never false-alarms.
        await loadCategorySuggestions();
        if (categorySuggestionsFromServer && Array.isArray(categorySuggestions)) {
            const knownKeys = new Set(categorySuggestions.map(standardizeCategoryName));
            const unknownNames = [...new Set(payload.categories
                .map((cat) => String(cat.name || '').trim())
                .filter((name) => name && !isSystemTimelinessCategoryName(name) && !knownKeys.has(standardizeCategoryName(name))))];
            if (unknownNames.length) {
                showToast(`နာမည်အသစ် ဖြစ်နေတယ် — Excel template column အသစ် ဖြစ်လာမယ်: ${unknownNames.join(', ')}`, 'warning');
            }
        }

        // Same soft warning for rule (metric) names: a name matching no
        // known rule in any group becomes a new template column. The
        // known set is flat across groups — the chips are contextual,
        // but validity is the name itself. Timeliness metrics are
        // system-driven and never warned. Warn only, never blocks.
        await loadRuleSuggestions();
        if (ruleSuggestionsFromServer && ruleSuggestions) {
            const knownRuleKeys = new Set(
                [...ruleSuggestions.values()].flat().map(standardizeCategoryName),
            );
            const unknownRules = [...new Set(payload.categories.flatMap((cat) =>
                isSystemTimelinessCategoryName(cat.name)
                    ? []
                    : (cat.deductions || [])
                        .map((ded) => String(ded.name || '').trim())
                        .filter((name) => name && !knownRuleKeys.has(standardizeCategoryName(name))),
            ))];
            if (unknownRules.length) {
                showToast(`နာမည်အသစ် ဖြစ်နေတယ် — Excel template column အသစ် ဖြစ်လာမယ်: ${unknownRules.join(', ')}`, 'warning');
            }
        }

        const fId = document.getElementById("fId").value;
        const url = fId ? `${API_BASE}/formulas/${fId}` : `${API_BASE}/formulas`;
        const method = fId ? "PUT" : "POST";

        try {
            const res = await fetch(url, {
                method: method,
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(payload)
            });
            // 🛡️ AUTH FIX
            if (res.status === 401 || res.status === 403) { window.location.href = '/auth/login'; return; }

            if (res.ok) {
                showToast(`Formula ${fId ? 'updated' : 'deployed'} successfully!`, "success");
                closeFormulasModal();
                loadDepartmentKPIs();
            } else {
                const err = await res.json();
                showToast(err.detail || "Validation Error", "error");
            }
        } catch (err) { showToast("System connectivity error.", "error"); }
    }

    // ==========================================
    // 2. EMPLOYEE RECORDS & INTERVENTIONS
    // ==========================================
    // Records count in the card header ("All records N", Users format).
    // Updated from the already-fetched array — no extra request.
    function setRecordsCount(n) {
        const el = document.getElementById("recordsCount");
        if (el) el.textContent = String(n);
    }

    // Same pattern for the other two list views.
    function setFormulaCount(n) {
        const el = document.getElementById("formulaCount");
        if (el) el.textContent = String(n);
    }
    function setDeptCount(n) {
        const el = document.getElementById("deptCount");
        if (el) el.textContent = String(n);
    }

    async function loadEmployeeRecords() {
        const tbody = document.getElementById("recordsTableBody");
        if (!tbody) {
            console.error("KPI employee records table body not found.");
            return;
        }
        tbody.innerHTML = `<tr><td colspan="6" class="p-16 text-center"><svg class="animate-spin h-8 w-8 text-blue-600 mx-auto mb-4" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24"><circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle><path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path></svg></td></tr>`;

        try {
            const res = await fetch(`${API_BASE}/dashboard/ranking?period_type=MONTHLY&limit=50`);
            // 🛡️ AUTH FIX
            if (res.status === 401 || res.status === 403) {
                tbody.innerHTML = '<tr><td colspan="6" class="p-10 text-center text-red-600" role="alert">Your session has expired. Redirecting to sign in.</td></tr>';
                window.location.href = '/auth/login';
                return;
            }
            if (!res.ok) throw new Error(`KPI records request failed (${res.status})`);

            const records = await res.json();
            if (!Array.isArray(records)) throw new Error("KPI records response must be an array.");
            setRecordsCount(records.length);

            tbody.innerHTML = "";
            if(records.length === 0) {
                tbody.innerHTML = '<tr><td colspan="6" class="p-10 sm:p-16 text-center text-slate-500 font-bold kg-empty-cell"><div class="kg-empty-state"><span class="kg-empty-icon" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M8 4H6a2 2 0 0 0-2 2v14h16V6a2 2 0 0 0-2-2h-2"/><rect x="8" y="2" width="8" height="5" rx="1"/><path d="M8 12h8M8 16h5"/></svg></span><span class="kg-empty-copy">No evaluation records found for the active cycle.</span></div></td></tr>';
                return;
            }

            // 🌟 SECURITY FIX: escapeHTML
            records.forEach((r, index) => {
                let badgeClass = r.grade === 'EXCELLENT' ? 'bg-emerald-50 text-emerald-700 ring-emerald-200' :
                                (r.grade === 'POOR' ? 'bg-red-50 text-red-700 ring-red-200' : 'bg-blue-50 text-blue-700 ring-blue-200');

                const freezeStatus = r.is_frozen
                    ? `<span class="px-2.5 sm:px-3 py-1 bg-slate-100 text-slate-600 rounded-lg text-[9px] sm:text-[10px] font-black uppercase ring-1 inset-ring tracking-wider">Locked</span>`
                    : `<span class="px-2.5 sm:px-3 py-1 bg-amber-50 text-amber-700 rounded-lg text-[9px] sm:text-[10px] font-black uppercase ring-1 ring-amber-200/50 shadow-sm tracking-wider">Open</span>`;

                const displayName = r.full_name || r.user_name || "Unknown";

                tbody.innerHTML += `
                    <tr class="hover:bg-slate-50/80 transition-colors border-b border-slate-100/60 animate-fade-in-up group">
                        <td data-label="EMPLOYEE" class="p-4 sm:p-5 font-black text-slate-900 whitespace-nowrap"><span class="inline-flex items-center gap-3">${window.kpiAvatarMarkup(r, 32)}<span>${escapeHTML(displayName)}</span></span></td>
                        <td data-label="DEPARTMENT" class="p-4 sm:p-5 text-[10px] sm:text-xs font-bold text-slate-500 uppercase tracking-wide whitespace-nowrap">${escapeHTML(r.department_name)}</td>
                        <td data-label="SCORE / 5.0" class="p-4 sm:p-5 font-black text-blue-900 text-center text-sm sm:text-base">${r.total_score.toFixed(2)}</td>
                        <td data-label="GRADE" class="p-4 sm:p-5"><span class="px-2 sm:px-3 py-1 sm:py-1.5 rounded-lg text-[9px] sm:text-[10px] font-black uppercase tracking-wider ring-1 inset-ring shadow-sm ${badgeClass}">${escapeHTML(r.grade)}</span></td>
                        <td data-label="STATUS" class="p-4 sm:p-5 text-center">${freezeStatus}</td>
                        <td data-label="ADMIN ACTIONS" class="p-4 sm:p-5 text-right space-x-1 sm:space-x-2 whitespace-nowrap">
                            <button type="button" data-intervention="override" data-record-id="${escapeHTML(r.id)}" data-user-name="${escapeHTML(displayName)}" class="text-[9px] sm:text-[10px] font-bold bg-white hover:bg-slate-50 text-slate-600 px-2 sm:px-3.5 py-1.5 sm:py-2 rounded-lg border border-slate-200 shadow-sm transition-colors opacity-100 sm:opacity-0 group-hover:opacity-100">Override</button>
                            <button type="button" data-intervention="deduct" data-record-id="${escapeHTML(r.id)}" data-user-name="${escapeHTML(displayName)}" class="text-[9px] sm:text-[10px] font-bold bg-white hover:bg-red-50 text-red-600 px-2 sm:px-3.5 py-1.5 sm:py-2 rounded-lg border border-slate-200 shadow-sm transition-colors opacity-100 sm:opacity-0 group-hover:opacity-100">Deduct</button>
                            <button type="button" data-freeze-record="${escapeHTML(r.id)}" data-frozen="${Boolean(r.is_frozen)}" class="text-[9px] sm:text-[10px] font-bold ${r.is_frozen ? 'bg-emerald-50 text-emerald-700 border-emerald-200 hover:bg-emerald-100' : 'bg-blue-50 text-blue-700 border-blue-200 hover:bg-blue-100'} px-2 sm:px-4 py-1.5 sm:py-2 rounded-lg border shadow-sm transition-colors opacity-100 sm:opacity-0 group-hover:opacity-100">${r.is_frozen ? 'Unfreeze' : 'Freeze'}</button>
                        </td>
                    </tr>
                `;
            });
            tbody.querySelectorAll("[data-intervention]").forEach(button => {
                button.addEventListener("click", () => openIntervention(
                    button.dataset.recordId,
                    button.dataset.intervention,
                    button.dataset.userName,
                ));
            });
            tbody.querySelectorAll("[data-freeze-record]").forEach(button => {
                button.addEventListener("click", () => freezeRecord(
                    button.dataset.freezeRecord,
                    button.dataset.frozen !== "true",
                ));
            });
        } catch(err) {
            console.error("Failed to load KPI employee records:", err);
            tbody.innerHTML = `
                <tr><td colspan="6" class="p-10 sm:p-16 text-center text-red-600" role="alert">
                    <p class="font-bold">Unable to load employee records.</p>
                    <p class="mt-1 text-sm">Please check your connection and try again.</p>
                    <button type="button" onclick="loadEmployeeRecords()" class="mt-4 rounded-lg bg-blue-700 px-4 py-2 font-bold text-white hover:bg-blue-800">Retry</button>
                </td></tr>`;
        }
    }

    function openIntervention(recordId, type, userName = "Employee") {
        const modal = document.getElementById("interventionModal");
        const content = document.getElementById("interventionModalContent");

        modal.classList.remove("hidden");
        window.SharedDialog && window.SharedDialog.open(modal, closeInterventionModal);
        void modal.offsetWidth;
        modal.classList.remove("opacity-0");
        content.classList.remove("scale-95");
        content.classList.add("scale-100");

        document.getElementById("intervRecordId").value = recordId;
        document.getElementById("intervType").value = type;
        document.getElementById("intervValue").value = "";
        document.getElementById("intervReason").value = "";

        if(type === 'override') {
            document.getElementById("interventionTitle").innerText = `Override Score: ${userName}`;
            document.getElementById("intervDesc").innerText = "Directly replace the calculated score. Maximum allowed score is 5.0.";
            document.getElementById("intervLabel").innerText = "New Final Score (0.0 - 5.0)";
        } else {
            document.getElementById("interventionTitle").innerText = `Apply Penalty: ${userName}`;
            document.getElementById("intervDesc").innerText = "Apply a manual penalty deduction to the employee's current score.";
            document.getElementById("intervLabel").innerText = "Points to Deduct";
        }
    }

    function closeInterventionModal() {
        window.SharedDialog && window.SharedDialog.close(document.getElementById("interventionModal"));
        const modal = document.getElementById("interventionModal");
        const content = document.getElementById("interventionModalContent");
        if (!modal || !content) {
            console.error("KPI intervention modal is missing required elements.");
            return;
        }
        modal.classList.add("opacity-0");
        content.classList.remove("scale-100");
        content.classList.add("scale-95");
        setTimeout(() => { modal.classList.add("hidden"); }, 300);
    }

    async function submitIntervention() {
        const id = document.getElementById("intervRecordId").value;
        const type = document.getElementById("intervType").value;
        const val = Number.parseFloat(document.getElementById("intervValue").value);
        const reason = document.getElementById("intervReason").value.trim();

        if(Number.isNaN(val) || !reason) return showToast("Value and Audit Reason are mandatory fields.", "error");

        const endpoint = `${API_BASE}/records/${id}/${type}`;
        const payload = type === 'override' ? { new_score: val, reason: reason } : { deduct_points: val, reason: reason };

        try {
            const res = await fetch(endpoint, {
                method: "PUT", headers: { "Content-Type": "application/json" },
                body: JSON.stringify(payload)
            });
            // 🛡️ AUTH FIX
            if (res.status === 401 || res.status === 403) { window.location.href = '/auth/login'; return; }

            if(res.ok) {
                showToast("Action logged and applied successfully.", "success");
                closeInterventionModal();
                loadEmployeeRecords();
            } else {
                const err = await res.json();
                showToast(err.detail || "Intervention failed.", "error");
            }
        } catch(err) { showToast("System connectivity error.", "error"); }
    }

    async function freezeRecord(id, freezeState) {
        if(!(await window.appConfirm(`Proceed with this action on the record?`, { title: "Confirm action" }))) return;
        try {
            const res = await fetch(`${API_BASE}/records/${id}/freeze`, {
                method: "PUT", headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ is_frozen: freezeState })
            });
            // 🛡️ AUTH FIX
            if (res.status === 401 || res.status === 403) { window.location.href = '/auth/login'; return; }

            if(res.ok) {
                showToast("Record status updated.", "success");
                loadEmployeeRecords();
            } else showToast("Action failed.", "error");
        } catch(err) { showToast("System connectivity error.", "error"); }
    }

    // ==========================================
    // 3. ROLE TRACKING SETTINGS
    // ==========================================
    async function loadDepartmentSettings() {
        const tbody = document.getElementById("deptSettingsTableBody");
        if (!tbody) {
            console.error("KPI role tracking table body not found.");
            return;
        }
        tbody.innerHTML = "<tr><td colspan='5' class='p-10 sm:p-16 text-center text-slate-500 font-bold'>Loading controls...</td></tr>";

        try {
            const [deptRes, setRes] = await Promise.all([
                fetch(`${DEPARTMENTS_API}?is_active=true`),
                fetch(`${API_BASE}/settings`)
            ]);

            // 🛡️ AUTH FIX
            if (deptRes.status === 401 || setRes.status === 401 || deptRes.status === 403) { window.location.href = '/auth/login'; return; }

            const depts = await deptRes.json();
            const settings = await setRes.json();
            setDeptCount(Array.isArray(depts) ? depts.length : 0);

            tbody.innerHTML = "";
            if(depts.length === 0) {
                tbody.innerHTML = "<tr><td colspan='5' class='p-10 sm:p-16 text-center text-slate-500 font-bold'>No departments available.</td></tr>";
                return;
            }

            // 🌟 SECURITY FIX: escapeHTML
            depts.forEach((dept, index) => {
                const l0 = settings.find(s => s.department_id === dept.id && s.level_name === 'L0')?.is_enabled || false;
                const l1 = settings.find(s => s.department_id === dept.id && s.level_name === 'L1')?.is_enabled || false;
                const l2 = settings.find(s => s.department_id === dept.id && s.level_name === 'L2')?.is_enabled || false;

                tbody.innerHTML += `
                    <tr class="hover:bg-slate-50/50 transition-colors border-b border-slate-100 animate-fade-in-up">
                        <td data-label="DEPARTMENT" class="p-4 sm:p-5 font-black text-slate-900 whitespace-nowrap">${escapeHTML(dept.name)}</td>
                        <td data-label="L0 (HEAD)" class="p-4 sm:p-5 text-center"><input type="checkbox" id="l0_${escapeHTML(dept.id)}" aria-label="L0 access for ${escapeHTML(dept.name)}" ${l0 ? 'checked' : ''} class="accent-blue-700 w-4 h-4 sm:w-5 sm:h-5 cursor-pointer rounded border-slate-300 kg-toggle"></td>
                        <td data-label="L1 (SUP)" class="p-4 sm:p-5 text-center"><input type="checkbox" id="l1_${escapeHTML(dept.id)}" aria-label="L1 access for ${escapeHTML(dept.name)}" ${l1 ? 'checked' : ''} class="accent-blue-700 w-4 h-4 sm:w-5 sm:h-5 cursor-pointer rounded border-slate-300 kg-toggle"></td>
                        <td data-label="L2 (STAFF)" class="p-4 sm:p-5 text-center"><input type="checkbox" id="l2_${escapeHTML(dept.id)}" aria-label="L2 access for ${escapeHTML(dept.name)}" ${l2 ? 'checked' : ''} class="accent-blue-700 w-4 h-4 sm:w-5 sm:h-5 cursor-pointer rounded border-slate-300 kg-toggle"></td>
                        <td data-label="ACTIONS" class="p-4 sm:p-5 text-right">
                            <button type="button" data-save-dept="${escapeHTML(dept.id)}" class="text-[10px] sm:text-[11px] bg-white hover:bg-slate-50 text-slate-700 border border-slate-300 px-3 sm:px-5 py-2 sm:py-2.5 rounded-lg font-black uppercase tracking-wider shadow-sm transition-all active:scale-95 w-24 sm:w-32 flex justify-center mx-auto sm:mr-0 kg-button">Apply</button>
                        </td>
                    </tr>
                `;
            });
            tbody.querySelectorAll("[data-save-dept]").forEach(button => {
                button.addEventListener("click", () => saveDeptLevelSettings(button.dataset.saveDept, button));
            });
        } catch (err) {
            tbody.innerHTML = "<tr><td colspan='5' class='p-10 sm:p-16 text-center text-red-500 font-bold'>Failed to load settings.</td></tr>";
        }
    }

    async function saveDeptLevelSettings(deptId, btnElement) {
        const l0Input = document.getElementById(`l0_${deptId}`);
        const l1Input = document.getElementById(`l1_${deptId}`);
        const l2Input = document.getElementById(`l2_${deptId}`);
        if (!l0Input || !l1Input || !l2Input || !btnElement) {
            console.error(`KPI role tracking controls not found for department ${deptId}.`);
            return;
        }
        const l0 = Boolean(l0Input.checked);
        const l1 = Boolean(l1Input.checked);
        const l2 = Boolean(l2Input.checked);

        const originalHtml = btnElement.innerHTML;
        btnElement.disabled = true;
        btnElement.innerHTML = `Saving...`;

        const payload = { l0_enabled: l0, l1_enabled: l1, l2_enabled: l2 };

        try {
            const res = await fetch(`${API_BASE}/settings/department/${deptId}/kpi-levels`, {
                method: "PUT", headers: { "Content-Type": "application/json" },
                body: JSON.stringify(payload)
            });
            // 🛡️ AUTH FIX
            if (res.status === 401 || res.status === 403) { window.location.href = '/auth/login'; return; }

            if (res.ok) {
                showToast("Tracking configuration applied.", "success");
            } else {
                showToast(await window.readServerError(res), "error");
                loadDepartmentSettings();
            }
        } catch (err) {
            showToast("Network error.", "error");
            loadDepartmentSettings();
        } finally {
            btnElement.disabled = false; btnElement.innerHTML = originalHtml;
        }
    }

    Object.assign(window, {
        addCategory,
        addDeduction,
        addRule,
        closeFormulasModal,
        closeInterventionModal,
        deleteFormula,
        editFormula,
        escapeHTML,
        fetchDepartments,
        freezeRecord,
        handleEvalTypeChange,
        handleMetricTypeChange,
        inferTargetDirection,
        isSystemTimelinessCategoryName,
        loadDepartmentKPIs,
        loadDepartmentSettings,
        loadEmployeeRecords,
        loadPositionsForDepartment,
        openFormulasModal,
        openIntervention,
        saveDeptLevelSettings,
        saveFormula,
        showToast,
        submitIntervention,
        updateTotalWeightIndicator,
        workflowAction
    });

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", initializeKpiPage, { once: true });
    } else {
        initializeKpiPage();
    }
