// Знімки карток Instagram для scripts/ig_batch.py: картка — це локальний HTML (історія 1080×1920, допис 1080×1350).
//   node tools/ig-story-shot.mjs <jobs.json>
//   jobs: [{ html, png, bare, width, height, ids: ['eyebrow', 'line', …], fit: { id, maxHeight, minFont } }, …]
// На кожну картку два знімки: bare — без тексту (фон для перевірки контрасту) і png — готова картка.
// fit: шрифт елемента зменшується кроками, доки текст не вміститься у maxHeight і не вилізе вбік.
// Останній рядок stdout — JSON: розміри кожного тексту з ids і чи справді знайшлися шрифти сайту.
// Мережі нема зовсім: будь-який запит не на file:// обривається. Нічого не публікує.
import '../browsers-env.cjs';
import { chromium } from 'playwright';
import { readFile } from 'node:fs/promises';
import { pathToFileURL } from 'node:url';

const [jobsFile] = process.argv.slice(2);
if (!jobsFile) { console.error('usage: node tools/ig-story-shot.mjs <jobs.json>'); process.exit(2); }
const jobs = JSON.parse(await readFile(jobsFile, 'utf8'));

const browser = await chromium.launch();
const reports = [];
try {
  const context = await browser.newContext({ viewport: { width: 1080, height: 1920 }, deviceScaleFactor: 1, locale: 'uk-UA' });
  await context.route('**/*', (route) => (route.request().url().startsWith('file://') ? route.continue() : route.abort()));
  const page = await context.newPage();
  for (const job of jobs) {
    await page.setViewportSize({ width: job.width || 1080, height: job.height || 1920 });
    await page.goto(pathToFileURL(job.html).href, { waitUntil: 'load' });
    await page.evaluate(() => document.fonts.ready);
    const report = await page.evaluate(({ ids, fit }) => {
      // document.fonts.check() каже true і для шрифту, якого нема; надійно — порівняти ширину із запасним
      const probe = (family, weight) => {
        const canvas = document.createElement('canvas').getContext('2d');
        const sample = 'Квартира Wi-Fi 24/7 central';
        canvas.font = `${weight} 80px monospace`;
        const fallback = canvas.measureText(sample).width;
        canvas.font = `${weight} 80px '${family}', monospace`;
        return Math.abs(canvas.measureText(sample).width - fallback) > 1;
      };
      let size = null;
      if (fit) {
        const element = document.getElementById(fit.id);
        size = parseFloat(getComputedStyle(element).fontSize);
        const tooBig = () => element.getBoundingClientRect().height > fit.maxHeight || element.scrollWidth > element.clientWidth + 1;
        while (tooBig() && size > fit.minFont) {
          size -= 4;
          element.style.fontSize = `${size}px`;
        }
      }
      const boxes = {};
      for (const id of ids) {
        const element = document.getElementById(id);
        if (!element) continue;
        const rect = element.getBoundingClientRect();
        boxes[id] = { x: rect.x, y: rect.y, w: rect.width, h: rect.height };
      }
      return { boxes, fontSize: size,
        fonts: { 'Cormorant Garamond': probe('Cormorant Garamond', 600), Inter: probe('Inter', 600) } };   // 600 — рубрика, вона є на кожній картці
    }, { ids: job.ids || ['line', 'site'], fit: job.fit || null });
    await page.evaluate(() => document.body.classList.add('bare'));
    await page.screenshot({ path: job.bare });
    await page.evaluate(() => document.body.classList.remove('bare'));
    await page.screenshot({ path: job.png });
    reports.push(report);
  }
} finally {
  await browser.close();
}
console.log(JSON.stringify(reports));
