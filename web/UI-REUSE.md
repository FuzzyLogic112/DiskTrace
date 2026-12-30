# DiskTrace 1.1.0 · UI implementation & reuse
The frontend is still the existing React/Vite app served by the loopback engine in pywebview. No fonts, analytics, CDN assets or login are needed. Tailwind, Motion and vendored components use the existing lockfile, not a new UI framework. This increment does not replace or certify the Windows native host.

| Candidate | Decision for 1.1.0 |
|---|---|
| [Motion Primitives](https://github.com/ibelick/motion-primitives) | Retain the existing MIT navigation, number, disclosure and transition components. Reusing their current interfaces avoids a migration. Local source headers and the locally shipped notice retain attribution. |
| [Cult UI](https://github.com/nolly-studio/cult-ui) | Retain the existing MIT progress and directional tabs; adapt the colours instead of replacing the components. |
| [React Bits](https://github.com/DavidHDev/react-bits/blob/main/LICENSE.md) | Upstream is MIT **plus Commons Clause**, not unrestricted MIT. Pointer spotlights add little to disk management. Reuse the application's existing static surface and a semantic article, remove the old vendored spotlight source from this version. Historical attribution remains. |
| [Aceternity UI](https://ui.aceternity.com) | No new code. Per-component/product terms were not independently established for a new import; no missing interaction justifies another dependency. |
| [Animate UI](https://github.com/imskyleen/animate-ui#license) | Upstream MIT + Commons Clause, not unrestricted MIT. Current tab/disclosure/transition controls already cover the need. |
| [Libraries.dev](https://libraries.dev) | The previously locked BorderBeam 1.4.1 package declares MIT. Keep lock compatibility; do not mount the effect on safety dialogs. A persistent file list and native dialog focus keep risk easier to read. |

## Reproducible checks (generated fixtures only)
From `web/`, install with the repository's pinned lock and build with `npm run build`. To exercise the actual built bundle with fixture API data, run `python qa/check_native_ui.py` using Playwright with its Chromium installed (optionally `DT_CHROMIUM=/path/to/chromium`). `--screenshots /tmp/disktrace-ui` saves a desktop light and narrow dark example outside the repository. This is not a test of a Windows tray, Windows scheduler, physical disks, WebView2 or the backup engine.

To test against the actual local Python engine rather than a fixture API, run python web/qa/check_live_sandbox_ui.py --screenshot /tmp/disktrace-ui/live-sandbox.png from the repository root after building. This launches the same application entry point with explicit --mode sandbox --headless and a new temporary state directory, refuses any non-virtual volume and exercises all eight tabs, scanning and two previews. Network requests for authorization, cleanup, backup execution or restore are blocked in this test by design. The screenshot is from the real test-data mode, not a user disk.
