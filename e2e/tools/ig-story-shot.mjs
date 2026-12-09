// Знімки кадрів історій Instagram для scripts/ig_batch.py: кадр — це локальний HTML 1080×1920.
//   node tools/ig-story-shot.mjs <jobs.json>     # [{ html, png, bare }, …] — шляхи до файлів
// На кожен кадр два знімки: bare — без тексту (фон для перевірки контрасту) і png — готовий кадр.
// Останній рядок stdout — JSON: розміри тексту (#line, #site) і чи справді знайшлися шрифти сайту.
// Мережі нема зовсім: будь-який запит не на file:// обривається. Нічого не публікує.
import '../browsers-env.cjs';
import { chromium } from 'playwright';
import { readFile } from 'node:fs/promises';
import { pathToFileURL } from 'node:url';

const [jobsFile] = process.argv.slice(2);
if (!jobsFile) { console.error('usage: node tools/ig-story-shot.mjs <jobs.json>'); process.exit(2); }
const jobs = JSON.parse(await readFile(jobsFile, 'utf8'));
const WIDTH = 1080, HEIGHT = 1920, MAX_LINE = WIDTH - 2 * 84, MIN_FONT = 60;

const browser = await chromium.launch();
const reports = [];
try {
  const context = await browser.newContext({ viewport: { width: WIDTH, height: HEIGHT }, deviceScaleFactor: 1, locale: 'uk-UA' });
  await context.route('**/*', (route) => (route.request().url().startsWith('file://') ? route.continue() : route.abort()));
  const page = await context.newPage();
  for (const job of jobs) {
    await page.goto(pathToFileURL(job.html).href, { waitUntil: 'load' });
    await page.evaluate(() => document.fonts.ready);
    const report = await page.evaluate(({ maxLine, minFont }) => {
      // document.fonts.check() каже true і для шрифту, якого нема; надійно — порівняти ширину із запасним
      const probe = (family, weight) => {
        const canvas = document.createElement('canvas').getContext('2d');
        const sample = 'Квартира Wi-Fi 24/7 central';
        canvas.font = `${weight} 80px monospace`;
        const fallback = canvas.measureText(sample).width;
        canvas.font = `${weight} 80px '${family}', monospace`;
        return Math.abs(canvas.measureText(sample).width - fallback) > 1;
      };
      const line = document.getElementById('line');
      let size = parseFloat(getComputedStyle(line).fontSize);
      while (line.getBoundingClientRect().width > maxLine && size > minFont) {
        size -= 4;
        line.style.fontSize = `${size}px`;
      }
      const box = (id) => {
        const rect = document.getElementById(id).getBoundingClientRect();
        return { x: rect.x, y: rect.y, w: rect.width, h: rect.height };
      };
      return { boxes: { line: box('line'), site: box('site') }, fontSize: size,
        fonts: { 'Cormorant Garamond': probe('Cormorant Garamond', 600), Inter: probe('Inter', 500) } };
    }, { maxLine: MAX_LINE, minFont: MIN_FONT });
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
