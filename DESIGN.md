# Shwe Min Thar KPI — Design System

## 1. Visual Theme
Premium liquid-glass, watery soft surfaces, low blur, sharp strong text. Role color combination NEVER changes.

## 2. Color Palette
- Super Admin: `#0A1931 #B3CFE5 #4A7FA7 #1A3D63 #F6FAFD`
- Employee: `#FFCA03 #F39500 #CD1818 #0F2C67`
- Admin/HR: `#EDC097 #BB5C38 #5C3D2E #2D2424`
- Login: red brand. Dark surfaces `#16213a`, text `#f8fafc`, muted `#e2e8f0`.

## 3. Typography
Inter (English) + Noto Sans Myanmar (Myanmar). Body >=16px, line-height 1.55-1.75. Headings 800-900. Text clear/strong, never dim.

## 4. Components
Buttons, inputs, cards, tables, badges/chips, toasts, modals, sidebar, topbar pills (language + Light/Dark sliding pill, persisted). States: hover, focus, active (running border 5s), disabled, loading (single overlay).

## 5. Layout
Sidebar + topbar + content. Desktop ~1280, mobile ~390. Full-width management pages. No Role Focus card. Logout one only.

## 6. Depth & Elevation
Soft shadows, glass translucency, low blur so text stays sharp. Blurred overlay for See more / calendar.

## 7. Do / Don't (Zenn rules)
DO: one language only (EN all-English / MY all-Myanmar), single loading whole project, dark text strong white, preview before real, wire broken UI to backend.
DON'T: change color combination, dim text, double spinner, remove broken UI, light boxes in dark, [object Object] errors.

## 8. Responsive
Mobile drawer sidebar, stacked cards, tables scroll, pills stay visible, touch targets >=40px.

## 9. Agent Prompt Guide
Use role palette only, body 16px+, dark `#16213a/#f8fafc`, single loading, one language, screenshots desktop+mobile light+dark opened-verified before handoff.

## 10. Anti-Slop Rules
No generic AI look: no purple/blue gradients, no emoji icons, no placeholder lorem, no fake data, no dim gray text, no duplicate labels. Every control must really work (wire backend, never remove broken UI).

## 11. UI Checklist (every handoff PASS/REVISE)
- [ ] Colors unchanged, liquid glass kept
- [ ] Text strong, contrast >=4.5:1 light+dark
- [ ] One language only, single loading
- [ ] Table scan easy, mobile stacked cards
- [ ] Tap targets >=44px mobile
- [ ] Screenshots desktop+mobile light+dark opened-verified, no error toast
Verdict: PASS / REVISE with reason.
