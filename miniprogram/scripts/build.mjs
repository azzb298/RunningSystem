import { readdir, copyFile, mkdir, writeFile, readFile } from 'node:fs/promises'
import { join, dirname } from 'node:path'
async function copy(dir) {
  for (const file of await readdir(dir, {withFileTypes: true})) {
    const path = join(dir, file.name)
    if (file.isDirectory()) await copy(path)
    else if (!file.name.endsWith('.ts')) {
      if(file.name.endsWith('.wxml')) {
        const source=await readFile(path,'utf8')
        if(/wx:(?:if|elif)="(?!\{\{)/.test(source))throw new Error(path+': conditional directive must be a bound expression')
      }
      const target = path.replace(/^src\//, 'dist/')
      await mkdir(dirname(target), {recursive: true})
      await copyFile(path, target)
    }
  }
}
await copy('src')
// Original synthesized 660Hz tone, 0.4 seconds. No network audio dependency.
const samples = 6400, sampleRate = 16000
const wav = Buffer.alloc(44 + samples * 2)
wav.write('RIFF'); wav.writeUInt32LE(36 + samples * 2, 4); wav.write('WAVEfmt ', 8)
wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20); wav.writeUInt16LE(1, 22)
wav.writeUInt32LE(sampleRate, 24); wav.writeUInt32LE(sampleRate * 2, 28)
wav.writeUInt16LE(2, 32); wav.writeUInt16LE(16, 34); wav.write('data', 36)
wav.writeUInt32LE(samples * 2, 40)
for (let i = 0; i < samples; i++) {
  const fade = Math.min(i / 320, (samples - 1 - i) / 320, 1)
  wav.writeInt16LE(Math.round(6000 * fade * Math.sin(2 * Math.PI * 660 * i / sampleRate)), 44 + i * 2)
}
await mkdir('dist/assets', {recursive: true})
await writeFile('dist/assets/probe.wav', wav)
