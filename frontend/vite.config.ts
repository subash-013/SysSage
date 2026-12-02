import react from '@vitejs/plugin-react';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parse as parseToml } from 'smol-toml';
import { defineConfig } from 'vitest/config';

interface DevServerSettings {
  frontendPort: number;
  backendUrl: string;
}

// The dev server takes its port and API target from the unified config.toml at the repository root.
export function readDevServerSettings(
  configPath = process.env.SYSSAGE_CONFIG ??
    resolve(dirname(fileURLToPath(import.meta.url)), '../config.toml'),
): DevServerSettings {
  let server: Record<string, unknown>;
  try {
    const section = parseToml(readFileSync(configPath, 'utf-8')).server;
    if (
      typeof section !== 'object' ||
      section === null ||
      Array.isArray(section) ||
      section instanceof Date
    ) {
      throw new Error('[server] must be a table');
    }
    server = section;
  } catch (error) {
    throw new Error(`Cannot read the [server] section of ${configPath}: ${String(error)}`);
  }
  const { frontend_dev_port: frontendPort, backend_port: backendPort, backend_host: host } = server;
  if (
    typeof frontendPort !== 'number' ||
    typeof backendPort !== 'number' ||
    !Number.isInteger(frontendPort) ||
    !Number.isInteger(backendPort) ||
    frontendPort < 1 ||
    frontendPort > 65535 ||
    backendPort < 1 ||
    backendPort > 65535 ||
    frontendPort === backendPort
  ) {
    throw new Error(`${configPath}: [server] ports must be different integers between 1 and 65535`);
  }
  if (typeof host !== 'string' || !host.trim()) {
    throw new Error(`${configPath}: [server] backend_host must be a non-empty string`);
  }
  // 0.0.0.0 means "listen everywhere" for the backend; the proxy must call it on loopback.
  const loopbackHost = host === '0.0.0.0' ? '127.0.0.1' : host === '::' ? '::1' : host;
  const backendHost = loopbackHost.includes(':') ? `[${loopbackHost}]` : loopbackHost;
  return { frontendPort, backendUrl: `http://${backendHost}:${backendPort}` };
}

const { frontendPort, backendUrl } = readDevServerSettings();

export default defineConfig({
  plugins: [react()],
  server: {
    host: '0.0.0.0',
    port: frontendPort,
    strictPort: true,
    proxy: {
      '/api': {
        target: backendUrl,
        changeOrigin: false,
        configure: (proxy) => {
          // Make sure nothing between the browser and the backend buffers the SSE stream.
          proxy.on('proxyRes', (proxyRes) => {
            if (String(proxyRes.headers['content-type'] ?? '').includes('text/event-stream')) {
              proxyRes.headers['cache-control'] = 'no-cache, no-transform';
              proxyRes.headers['x-accel-buffering'] = 'no';
            }
          });
        },
      },
    },
  },
  build: { outDir: 'dist', sourcemap: false },
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./src/test/setup.ts'],
    css: false,
  },
});
