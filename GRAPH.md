# KPI Chart Rules (Tufte)
- Data-ink ratio high: no chartjunk, no 3D, no heavy gridlines.
- Direct labels over legends where possible; axis labels strong readable light+dark.
- Real data only, gaps shown as gaps never zero; no fake metrics.
- Colors: role palette unchanged; dark chart text #f8fafc, grid faint.
- Health graphs: latency trend, pool %, MinIO/Redis latency, data flow, activity, status timeline.
- No React/xyflow — Chart.js vendored only (Express/Nunjucks stack).
- Mobile: stacked charts, tap targets >=44px, readable 16px labels.
