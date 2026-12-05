import {spawnSync} from 'node:child_process';
import {mkdirSync} from 'node:fs';

mkdirSync(new URL('../out/', import.meta.url), {recursive: true});
const result = spawnSync('npx', ['remotion', 'render', 'src/index.ts', 'TableFlow', 'out/tableflow.mp4'], {
  stdio: 'inherit',
  cwd: new URL('..', import.meta.url),
});
process.exit(result.status ?? 1);
