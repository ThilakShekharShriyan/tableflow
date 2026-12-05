import {spawnSync} from 'node:child_process';
import {mkdirSync} from 'node:fs';

const frame = process.argv[2] ?? '180';
mkdirSync(new URL('../out/', import.meta.url), {recursive: true});
const result = spawnSync(
  'npx',
  ['remotion', 'still', 'src/index.ts', 'TableFlow', 'out/still.png', `--frame=${frame}`],
  {stdio: 'inherit', cwd: new URL('..', import.meta.url)},
);
process.exit(result.status ?? 1);
