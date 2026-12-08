import { readFile, mkdir, writeFile } from 'node:fs/promises'
const fixture = JSON.parse(await readFile('../tests/fixtures/m1-replay.json', 'utf8'))
await mkdir('src/dev', {recursive: true})
await writeFile('src/dev/fixtures.generated.ts',
  '// Generated from tests/fixtures/m1-replay.json. Do not edit.\n' +
  'export const replayCases = ' + JSON.stringify(fixture, null, 2) + ' as const\n')
