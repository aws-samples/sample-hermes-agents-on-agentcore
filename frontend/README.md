# Portal frontend

React + Vite, with shadcn/ui (New York / Radix) components and Tailwind CSS v4.
The existing paper/forest workspace layout and backend API contracts are preserved.

## Develop and verify

```sh
npm ci
npm run dev
npm run build
npm test
```

From the repository root, the browser smoke suite uses a dedicated port and mocked
API responses. It does not access the deployed portal, Cognito, or AWS:

```sh
# Terminal 1 (test the built assets)
npm --prefix frontend run build
npm --prefix frontend run preview -- --port 5187 --strictPort
# Terminal 2
uv run --with playwright python frontend/tests/shadcn_smoke.py
```

If Chromium is not installed, run `uv run --with playwright playwright install chromium`.
The smoke suite checks dialog focus/keyboard dismissal, agent creation and settings
payloads, the availability switch, admin tabs, confirmation dialogs, team creation,
the login link, and mobile overflow. Screenshots go into `.deployment/shadcn-*.png`.

## Component ownership and styling

- `components.json` configures the shadcn CLI. Components live in `src/components/ui/`
  and are checked-in source, not a runtime dependency on the shadcn CLI.
- `src/lib/utils.ts` supplies the local `cn` class-merging helper.
- `src/shadcn.css` maps semantic Tailwind tokens to the existing palette and imports
  legacy layout styles into the components layer. Tailwind utilities can override
  those styles without increasing selector specificity.
- `src/style.css` retains the application-specific layout, typography and responsive
  rules. New shared controls should use the components rather than native controls
  with additional one-off CSS.
- `NativeSelect` preserves native select behavior, including multi-selection in the
  admin portal; its chevron is hidden for multi-select controls.
- `ConfirmationDialog` replaces browser confirmation prompts and restores keyboard
  focus to the invoking control on cancel.

Use `npx shadcn@latest add <component>` here to add another component. Review generated
imports: this project uses `@/lib/utils` rather than the optional external `cn` package.
Do not overwrite locally customized components without reviewing the diff.

The shadcn source license is preserved in `src/components/ui/LICENSE`.
