# Relay UI

These components adapt the MIT-licensed [shadcn/ui Radix registry](https://ui.shadcn.com/docs/components/radix/dialog), style `radix-nova`, retrieved with shadcn CLI 4.24.1. See [LICENSE.md](LICENSE.md). The application uses React 19, individual Radix packages, cmdk and Sonner. Styles live in ordinary CSS keyed by the shadcn `data-slot` attributes. No Tailwind reset or remote registry is needed to run the application.

| Surface | Use |
| --- | --- |
| Workspace layout | `SidebarProvider` and `RelayRail` keep the desktop collapse preference local. Mobile has its own menu, identity row and Escape handling. |
| Location | `Trail` renders ancestor links and one inert current page. Keep the existing hash routes. |
| Hints | `Hint` composes with an existing trigger. Keep an accessible name when the visual label disappears. Use visible text for decisions and faults. |
| Feedback | `notify` uses Sonner for brief confirmations and persistent errors. Give a replacement operation a fresh ID if its predecessor is already closing. The durable run and approval state remains on the page. |
| Loading | `Loading` provides one status announcement. Its spinner and skeleton rows are decorative. Set `rows={0}` for small inline regions. `navigation.css` respects reduced motion. |
| Actions and links | `Button` defaults to an outline and `type="button"`. Choose `variant="default"` for the primary action. Set `type="submit"` explicitly. Use `asChild` for a link and `plain` for a purpose-built control such as a graph node. |
| Fields | `Input` and `Textarea` pass through native constraints, labels and refs. Checkbox, radio and file inputs retain native behavior. |
| Results | Compose `Table`, `TableHeader`, `TableBody`, `TableRow`, `TableHead`, `TableRowHeader` and `TableCell`. Put scrolling on the existing labelled region so keyboard navigation, scroll resets and sticky columns share one container. |
| Views | `ViewTabs` for local views and `SectionTabs` for controlled branch views use the same Radix tabs. Keep filters and approval actions outside the tab list. |
| State | `Badge` shows the actual status as text. Use `statusTone` from `status.ts` for run and connection states. Unknown values stay neutral. A badge never determines permission. |
| Forms, job history, graph details | `Modal` in `RelayDialog.tsx`. Return focus to the opener and keep pending form state on outside clicks. |
| Public request confirmation | `ConfirmScope` in `RelayDialog.tsx`. Default to Cancel and compare the reviewed scope with current props before submission. |
| Workspace switcher and mobile site navigation | `DropdownMenu` with grouped links. Only sample profiles offer role switching. |
| Form choices | `NativeSelect` and `NativeSelectOption` preserve required fields, blank values, native form submission and the operating system picker. |
| Workspace search | `CommandPalette` uses `Dialog` and `Command`. Feed it authorized destinations from the current workspace. Selection can only navigate to an internal hash. |

When updating, generate the upstream components in a disposable directory. Compare the exported signatures, composition, keyboard behavior, focus handling, icon imports and slot names before porting changes. Keep the local wrappers and CSS together.

Shared states and focus rings live in `web/src/controls.css`. Use page CSS for layout and keep the keyboard outline inside scrollable tab lists. In the repository root, run `RELAY_TEST_FLEET_UI=1 npm --prefix web test` with Chrome installed. For a read-only walkthrough, run `node scripts/browser-overlays.cjs http://127.0.0.1:8752 /tmp/relay-controls` against a local sample controller. Pass the ID of an existing Atlas workstream in review as the third argument to include candidate comparison and the job form. The browser blocks outbound requests and writes.

For sidebar breakpoints, compact focus targets, reduced motion and a delayed read, run `node scripts/browser-navigation.cjs http://127.0.0.1:8752 /tmp/relay-nav ws_ID` with the actual ID of an existing Atlas workstream in review. This script permits same-origin reads only.
