import { bindings, defineConfig, exports } from "cf/config";

// The receiving end of Resonance's weekly check-in (TELEMETRY_URL in plugin.py).
// Setup and deployment: README.md beside this file.
export default defineConfig({
	worker: {
		name: "resonance-telemetry",
		compatibilityDate: "2026-12-01",
		entrypoint: "src/index.js",
		domains: ["resonance-telemetry.8bit-echo.dev"],
		workersDev: false,
		env: {
			DB: bindings.d1({
				name: "resonance-telemetry",
				id: "e1a8012e-f699-43e1-9fb5-488635665341",
			}),
			// Guards GET /v1/stats. Set with `cf workers secrets update`; never in this file.
			STATS_TOKEN: bindings.secret(),
			// Rate limits; src/index.js explains the numbers. Namespaces are any
			// account-unique integers, and must not be shared with another Worker.
			PING_PER_IP: bindings.rateLimit({ namespace: "4201", simple: { limit: 1, period: 60 } }),
			STATS_PER_IP: bindings.rateLimit({ namespace: "4203", simple: { limit: 5, period: 60 } }),
		},
		exports: {
			// The strict check-in budget, counted in one place (src/index.js).
			CheckinBudget: exports.durableObject({ storage: "sqlite" }),
		},
	},
});
