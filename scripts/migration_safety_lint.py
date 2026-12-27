#!/usr/bin/env python3
"""Migration safety lint for the KPI project (Alembic + PostgreSQL).

Static checks over migrations/versions/*.py. No DB connection.
Rules (severity MUST = blocks merge, SHOULD = fix or justify):

MUST
  M1  downgrade() exists and is not a bare pass/raise
  M2  revision id <= 255 chars (alembic_version width) and unique
  M3  single head across the whole chain
  M4  add_column NOT NULL without server_default (breaks existing rows)
  M5  drop_table / drop_column in upgrade() (data loss; needs explicit
      ALLOW-DROP comment + backup note)
  M6  raw op.execute with DELETE/UPDATE/TRUNCATE/DROP (data mutation in
      migration; needs ALLOW-DATA comment)
SHOULD
  S1  create unique index/constraint without a duplicate pre-check
      (SELECT ... HAVING / RuntimeError guard) -- fails late on dirty DB
  S2  add_column with server_default but no backfill consideration note
      is fine; instead: FK without ondelete stated explicitly
  S3  revision id format YYYYMMDD_snake_case (legacy ids exempt-listed)
  S4  postgresql_where without sqlite_where (tests run SQLite; partial
      index silently full-unique there)

Usage: migration_safety_lint.py [versions_dir] [--baseline FILE]
       migration_safety_lint.py [versions_dir] --write-baseline FILE
Exit 1 if any MUST finding. With --baseline, historical findings listed
in FILE are accepted; exit 1 only on a NEW MUST finding (new SHOULD
findings print as warnings). Baseline lines are compared as a multiset,
so adding another copy of an already-baselined finding still counts.
"""
import ast
import collections
import os
import re
import sys

LEGACY_IDS = {
    "51f24dd3e99c", "add_is_deleted_to_kpi_tables",
}


def parse(path):
    src = open(path, encoding="utf-8").read()
    tree = ast.parse(src)
    revision = down = None
    funcs = {}
    for node in tree.body:
        if isinstance(node, ast.AnnAssign):
            name = getattr(node.target, "id", None)
            node = ast.Assign(targets=[node.target], value=node.value)
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            name = getattr(node.targets[0], "id", None)
            if name == "revision":
                revision = ast.literal_eval(node.value)
            elif name == "down_revision":
                try:
                    down = ast.literal_eval(node.value)
                except Exception:
                    down = "?"
        elif isinstance(node, ast.FunctionDef):
            funcs[node.name] = node
    return src, revision, down, funcs


def calls_in(func):
    out = []
    if func is None:
        return out
    for node in ast.walk(func):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            out.append(node)
    return out


def kw(call, name):
    for k in call.keywords:
        if k.arg == name:
            return k.value
    return None


def const(node):
    try:
        return ast.literal_eval(node)
    except Exception:
        return None


def lint_file(path):
    src, revision, down, funcs = parse(path)
    name = os.path.basename(path)
    findings = []  # (severity, rule, detail)

    if revision is None:
        findings.append(("MUST", "M2", "no revision id"))
    else:
        if len(revision) > 255:
            findings.append(("MUST", "M2", f"revision id {len(revision)} chars"))
        if revision not in LEGACY_IDS and not re.fullmatch(
                r"\d{8}_[a-z0-9_]+", revision):
            findings.append(("SHOULD", "S3", f"revision id format: {revision}"))

    down_fn = funcs.get("downgrade")
    is_merge = isinstance(down, (tuple, list))
    if down_fn is None and not is_merge:
        findings.append(("MUST", "M1", "no downgrade()"))
    else:
        body = [n for n in down_fn.body
                if not (isinstance(n, ast.Expr)
                        and isinstance(n.value, ast.Constant))]
        if not is_merge and (not body or all(
                isinstance(n, (ast.Pass, ast.Raise)) for n in body)):
            findings.append(("MUST", "M1", "downgrade() is empty/pass/raise"))

    up = funcs.get("upgrade")
    for call in calls_in(up):
        method = call.func.attr
        if method in ("drop_table", "drop_column"):
            if "ALLOW-DROP" not in src:
                findings.append(("MUST", "M5",
                                 f"{method} in upgrade() without ALLOW-DROP"))
        elif method == "add_column" and len(call.args) >= 2:
            col = call.args[1]
            if isinstance(col, ast.Call):
                nullable = const(kw(col, "nullable")) if kw(col, "nullable") else None
                if nullable is False and kw(col, "server_default") is None \
                        and kw(col, "default") is None:
                    findings.append(("MUST", "M4",
                                     "add_column NOT NULL without server_default"))
        elif method == "execute" and call.args:
            sql = const(call.args[0]) or ""
            if re.search(r"\b(DELETE|UPDATE|TRUNCATE|DROP)\b", str(sql), re.I):
                if "ALLOW-DATA" not in src:
                    findings.append(("MUST", "M6",
                                     "raw data-mutating SQL without ALLOW-DATA"))
        elif method in ("create_index", "create_unique_constraint"):
            unique = method == "create_unique_constraint" or \
                const(kw(call, "unique")) is True
            if unique and "HAVING" not in src and "RuntimeError" not in src \
                    and "create_table" not in src:
                findings.append(("SHOULD", "S1",
                                 "unique index without duplicate pre-check"))
            if kw(call, "postgresql_where") is not None \
                    and kw(call, "sqlite_where") is None:
                findings.append(("SHOULD", "S4",
                                 "postgresql_where without sqlite_where"))

    # S2: FK without explicit ondelete anywhere in file
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr in ("ForeignKey", "ForeignKeyConstraint"):
            if kw(node, "ondelete") is None:
                findings.append(("SHOULD", "S2", "FK without explicit ondelete"))
                break

    return revision, down, findings


def finding_lines(all_findings):
    return sorted(f"[{sev}] {rule} {f}: {detail}"
                  for f, sev, rule, detail in all_findings)


def main():
    args = sys.argv[1:]
    baseline_path = write_path = None
    if "--baseline" in args:
        i = args.index("--baseline")
        baseline_path, args = args[i + 1], args[:i] + args[i + 2:]
    if "--write-baseline" in args:
        i = args.index("--write-baseline")
        write_path, args = args[i + 1], args[:i] + args[i + 2:]
    versions = args[0] if args else "migrations/versions"
    files = sorted(f for f in os.listdir(versions) if f.endswith(".py"))
    revisions, parents, all_findings = {}, set(), []
    for f in files:
        revision, down, findings = lint_file(os.path.join(versions, f))
        if revision:
            if revision in revisions:
                all_findings.append((f, "MUST", "M2", "duplicate revision id"))
            revisions[revision] = f
        if isinstance(down, (tuple, list)):
            parents.update(down)
        elif down:
            parents.add(down)
        for sev, rule, detail in findings:
            all_findings.append((f, sev, rule, detail))
    heads = [r for r in revisions if r not in parents]
    if len(heads) != 1:
        all_findings.append(("(chain)", "MUST", "M3",
                             f"{len(heads)} heads: {heads}"))

    must = [x for x in all_findings if x[1] == "MUST"]
    should = [x for x in all_findings if x[1] == "SHOULD"]
    print(f"{len(files)} migrations, head: {heads}")
    print(f"MUST findings: {len(must)}   SHOULD findings: {len(should)}")
    lines = finding_lines(all_findings)

    if write_path:
        with open(write_path, "w", encoding="utf-8") as fh:
            fh.write("# Migration safety lint baseline — historical findings in\n"
                     "# already-applied migrations (see DATA.md). CI fails on\n"
                     "# any NEW MUST finding not listed here. Regenerate only\n"
                     "# with review: migration_safety_lint.py --write-baseline\n")
            fh.write("\n".join(lines) + "\n")
        print(f"Baseline written: {write_path} ({len(lines)} findings)")
        sys.exit(0)

    if baseline_path:
        with open(baseline_path, encoding="utf-8") as fh:
            baseline = [ln.strip() for ln in fh
                        if ln.strip() and not ln.startswith("#")]
        new = list((collections.Counter(lines)
                    - collections.Counter(baseline)).elements())
        stale = list((collections.Counter(baseline)
                      - collections.Counter(lines)).elements())
        new_must = [ln for ln in new if ln.startswith("[MUST]")]
        new_should = [ln for ln in new if ln.startswith("[SHOULD]")]
        print(f"Baseline: {len(baseline)} known findings; "
              f"new MUST: {len(new_must)}, new SHOULD: {len(new_should)}")
        for ln in sorted(new_must):
            print(f"  NEW {ln}")
        for ln in sorted(new_should):
            print(f"::warning::New migration SHOULD finding: {ln}")
        for ln in sorted(stale):
            print(f"  (baseline entry no longer present: {ln})")
        if new_must:
            print("Migration safety gate FAILED: fix the new MUST "
                  "finding(s) or justify via ALLOW-DROP/ALLOW-DATA "
                  "comment + backup note (see DATA.md).")
            sys.exit(1)
        print("Migration safety gate passed (no new MUST findings).")
        sys.exit(0)

    for ln in lines:
        print(f"  {ln}")
    sys.exit(1 if must else 0)


if __name__ == "__main__":
    main()
