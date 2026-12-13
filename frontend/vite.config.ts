import tailwindcss from '@tailwindcss/vite';
import adapter from '@sveltejs/adapter-static';
import { sveltekit } from '@sveltejs/kit/vite';
import { defineConfig } from 'vite';
import pkg from './package.json' with { type: 'json' };

// Backend for the dev server proxy (only /api/v1 is forwarded, no CORS needed).
const backend = process.env.COMCONTROL_BACKEND ?? 'http://127.0.0.1:8080';

export default defineConfig({
	// Stamped from the release tag by the release workflow; 0.0.0 in local builds.
	define: { __APP_VERSION__: JSON.stringify(pkg.version) },
	plugins: [
		tailwindcss(),
		sveltekit({
			compilerOptions: {
				// Force runes mode for the project, except for libraries. Can be removed in svelte 6.
				runes: ({ filename }) =>
					filename.split(/[/\\]/).includes('node_modules') ? undefined : true
			},
			// Single page application: index.html is the fallback, served by the
			// backend only for known client routes.
			adapter: adapter({ fallback: 'index.html' })
		})
	],
	server: {
		proxy: {
			'/api/v1': { target: backend, changeOrigin: false }
		}
	}
});
