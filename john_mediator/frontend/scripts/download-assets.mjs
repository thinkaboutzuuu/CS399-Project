// Saves the Figma icons and avatar into public/figma/.
// The links expire 7 days after 2026-11-30. Run once, then commit the files.
import { mkdir, writeFile } from 'node:fs/promises';

const base = 'https://www.figma.com/api/mcp/asset/';
const exportSet = `${base}226eafd6-a6f7-45eb-bf41-b0033dd7ba7f/`;

const assets = {
  'avatar.png': `${exportSet}01471.png`,
  'logo.svg': `${exportSet}0aeb0.svg`,
  'collapse.svg': `${exportSet}eaec9.svg`,
  'search.svg': `${exportSet}dbe72.svg`,
  'dashboard.svg': `${exportSet}08bbb.svg`,
  'patients.svg': `${exportSet}f46cd.svg`,
  'chevron-closed.svg': `${exportSet}db66b.svg`,
  'analyses.svg': `${exportSet}246b1.svg`,
  'statistics.svg': `${exportSet}76657.svg`,
  'settings.svg': `${exportSet}954d0.svg`,
  'logout.svg': `${exportSet}624eb.svg`,
  'arrow-right.svg': `${exportSet}48e2e.svg`,
  'chevron-down.svg': `${exportSet}d2164.svg`,
  'ask-search.svg': `${base}6b78eada-78e4-43a0-a617-9ad9ea3c6494.svg`,
};

const outDir = new URL('../public/figma/', import.meta.url);
await mkdir(outDir, { recursive: true });

for (const [name, url] of Object.entries(assets)) {
  try {
    const res = await fetch(url);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    await writeFile(new URL(name, outDir), Buffer.from(await res.arrayBuffer()));
    console.log(`saved  ${name}`);
  } catch (err) {
    console.error(`FAILED ${name}: ${err.message}`);
    process.exitCode = 1;
  }
}
