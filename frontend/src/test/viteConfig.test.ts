// @vitest-environment node
import { mkdtempSync, rmdirSync, unlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { readDevServerSettings } from '../../vite.config';

describe('unified dev server configuration', () => {
  let directory: string;
  let configPath: string;

  beforeEach(() => {
    directory = mkdtempSync(join(tmpdir(), 'syssage-vite-'));
    configPath = join(directory, 'config.toml');
  });

  afterEach(() => {
    unlinkSync(configPath);
    rmdirSync(directory);
  });

  it('reports a non-table server section', () => {
    writeFileSync(configPath, 'server = []');
    expect(() => readDevServerSettings(configPath)).toThrow('[server] must be a table');
  });

  it.each([0, 65536, 9702, 1.5])('rejects invalid backend port %s', (backendPort) => {
    writeFileSync(
      configPath,
      `[server]\nfrontend_dev_port = 9702\nbackend_port = ${backendPort}\nbackend_host = "::"`,
    );
    expect(() => readDevServerSettings(configPath)).toThrow('different integers');
  });

  it.each([
    ['0.0.0.0', 'http://127.0.0.1:9701'],
    ['::', 'http://[::1]:9701'],
    ['::1', 'http://[::1]:9701'],
  ])('uses the correct loopback proxy address for %s', (host, backendUrl) => {
    writeFileSync(
      configPath,
      `[server]\nfrontend_dev_port = 9702\nbackend_port = 9701\nbackend_host = "${host}"`,
    );
    expect(readDevServerSettings(configPath)).toEqual({ frontendPort: 9702, backendUrl });
  });
});
