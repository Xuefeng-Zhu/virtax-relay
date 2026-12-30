# Relay UI

These components adapt the MIT-licensed [shadcn/ui Radix registry](https://ui.shadcn.com/docs/components/radix/dialog), style `radix-nova`, retrieved with shadcn CLI 4.24.1. See [LICENSE.md](LICENSE.md). The application uses React 19, individual Radix packages and cmdk. Styles live in ordinary CSS keyed by the shadcn `data-slot` attributes. No Tailwind reset or remote registry is needed to run the application.

| Surface | Use |
| --- | --- |
| Forms, job history, graph details | `Modal` in `RelayDialog.tsx`. Return focus to the opener and keep pending form state on outside clicks. |
| Public request confirmation | `ConfirmScope` in `RelayDialog.tsx`. Default to Cancel and compare the reviewed scope with current props before submission. |
| Workspace switcher and mobile site navigation | `DropdownMenu` with grouped links. Only sample profiles offer role switching. |
| Form choices | `NativeSelect` and `NativeSelectOption` preserve required fields, blank values, native form submission and the operating system picker. |
| Workspace search | `CommandPalette` uses `Dialog` and `Command`. Feed it authorized destinations from the current workspace. Selection can only navigate to an internal hash. |

When updating, generate the upstream components in a disposable directory. Compare the exported signatures, composition, keyboard behavior, focus handling, icon imports and slot names before porting changes. Keep the local wrappers and CSS together.
