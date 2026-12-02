/**
 * Своя статистика (analytics/, static/analytics.js): маяк /t іде, сторінка не ламається.
 * Смока вмикає ANALYTICS_DB у playwright.config.ts, тож скрипт і rrweb працюють у кожному сценарії;
 * тут — лише що пакет реально відправився і сервер відповів 204.
 */
import { test, expect } from './fixtures';
import { IS_LIVE } from '../smoke-env';
import { APT_A, APT_B, addDays, availability, freeStay, stayBlocked } from './helpers';

test.describe('Група 7 · Статистика', () => {
  test('маяк /t іде з головної, запис rrweb вантажиться, JS-помилок нема', { tag: '@critical' }, async ({ page, jsErrors }) => {
    const beacon = page.waitForResponse((r) => new URL(r.url()).pathname === '/t' && r.request().method() === 'POST');
    const rec = page.waitForRequest((r) => r.url().includes('/static/vendor/rrweb-record-'));
    await page.goto('/');
    await expect(page.locator('script[src*="analytics.js"]')).toHaveCount(1);
    await page.mouse.wheel(0, 900);
    await page.locator('body').click({ position: { x: 5, y: 5 } });
    await rec;
    // пакет іде сам за 4 с; чекаємо його, а не ховаємо сторінку
    const r = await beacon;
    expect(r.status(), 'відповідь /t').toBe(204);
    expect(r.request().postData() ?? '', 'у пакеті є перегляд сторінки').toContain('"k":"pv"');
    expect(jsErrors, 'JS-помилки сторінки').toEqual([]);
  });

  // 30.10: async-маяк вантажився після main.js — котировка з дат у URL ішла повз обгортку fetch,
  // і крок «price» губився. Тепер маяк синхронний і раніше за main.js.
  test('прихід на квартиру з датами в URL дає крок price', { tag: '@critical' }, async ({ page, request, jsErrors }) => {
    const s = freeStay(await availability(request, APT_A), 2);
    test.skip(!s, 'нема двох вільних ночей у фейку');
    // повільна мережа: маяк приходить на 1,5 с пізніше — main.js однаково мусить чекати на нього
    await page.route(/\/static\/analytics\.js/, async (r) => { await new Promise((ok) => setTimeout(ok, 1500)); await r.continue(); });
    const price = page.waitForRequest((r) => new URL(r.url()).pathname === '/t' && r.method() === 'POST'
      && (r.postData() ?? '').includes('"st":"price"'));
    await page.goto(`/apartment/${APT_A}?check_in=${s!.ci}&check_out=${s!.co}`);
    await price;
    expect(jsErrors, 'JS-помилки сторінки').toEqual([]);
  });

  // 30.10: посилання, після якого сторінка пішла (pagehide) пізніше 1 с, — не мертвий клік.
  // Окрема сторінка через route: на головній слайдер сам рухає DOM і сховав би dd будь-де.
  test('повільне посилання — не мертвий клік, кнопка без реакції — мертвий', async ({ page }) => {
    const html = (body: string) => `<!doctype html><html><body style="margin:0;height:900px">${body}`
      + '<script src="/static/analytics.js"></script></body></html>';
    await page.route(/\/__dead$/, (r) => r.fulfill({ contentType: 'text/html', body: html(
      '<button id="mute" style="margin:40px">нічого</button><a id="slow" href="/__slow" style="margin:40px">далі</a>') }));
    await page.route(/\/__slow$/, async (r) => {
      // 6 с: старий код слав би dd звичайним пакетом за 4 с, ще до відходу (маяк у pagehide смока не бачить)
      await new Promise((ok) => setTimeout(ok, 6000));
      await r.fulfill({ contentType: 'text/html', body: html('<p>прийшли</p>') });
    });
    const sent: string[] = [];
    page.on('request', (r) => { if (new URL(r.url()).pathname === '/t') sent.push(r.postData() ?? ''); });
    await page.goto('/__dead');
    // уміє сказати «так»: кнопка без реакції за 1 с — dd, пакет за ≤ 4 с
    const dd = page.waitForRequest((r) => new URL(r.url()).pathname === '/t' && (r.postData() ?? '').includes('"k":"dd"'));
    await page.locator('#mute').click();
    await dd;
    const before = sent.join('').split('"k":"dd"').length;
    await page.locator('#slow').click();
    await page.waitForURL(/\/__slow$/);
    await page.waitForTimeout(500);
    expect(sent.join('').split('"k":"dd"').length, 'посилання з навігацією через 6 с — без dd').toBe(before);
  });

  // 30.10, правило dead 2 (static/analytics.js, ACT): dd — лише по тому, що обіцяє дію (кнопка, день
  // календаря, cursor:pointer); тап по декору без реакції — dx, у мертві не йде.
  test('мертвий клік лише по цілі, що обіцяє дію; декор — dx', async ({ page }) => {
    await page.route(/\/__decor$/, (r) => r.fulfill({ contentType: 'text/html', body: '<!doctype html><html>'
      + '<body style="margin:0;height:900px"><p id="decor" style="margin:40px">просто текст</p>'
      + '<span class="flatpickr-day" id="day" style="display:inline-block;margin:40px">5</span>'
      + '<span id="hand" style="cursor:pointer;display:inline-block;margin:40px">рука</span>'
      + '<script src="/static/analytics.js"></script></body></html>' }));
    const events: any[] = [];
    page.on('request', (r) => {
      if (new URL(r.url()).pathname !== '/t') return;
      try { events.push(...(JSON.parse(r.postData() ?? '{}').e ?? [])); } catch { /* шматок запису rrweb */ }
    });
    const rec = page.waitForRequest((r) => r.url().includes('/static/vendor/rrweb-record-'));
    await page.goto('/__decor');
    await rec;                          // rrweb на старті сам чіпає DOM — клікаємо після нього
    await page.waitForTimeout(1000);
    for (const id of ['#decor', '#day', '#hand']) {
      await page.locator(id).click();
      await page.waitForTimeout(1200);   // окремі вікна сторожа на кожен клік
    }
    const got = () => events.filter((e) => e.k === 'dd' || e.k === 'dx').map((e) => `${e.k} ${e.s} ${e.dv}`).sort();
    await expect.poll(got, { timeout: 8000 }).toEqual(['dd span#day 2', 'dd span#hand 2', 'dx p#decor 2']);
  });

  // 23.11: гість натиснув «Забронювати» в hero-пошуку й пішов — обрив запитів переходом дав je
  // «The I/O read operation failed.». Обрив при відході — не je; той самий обрив на живій сторінці — je.
  // Submit без дат лише відкриває календар (preventDefault), тож сторінка лишається і пакет видно.
  test('мережевий обрив після submit hero-пошуку — без je, на живій сторінці — je', async ({ page }) => {
    const events: any[] = [];
    page.on('request', (r) => {
      if (new URL(r.url()).pathname !== '/t') return;
      try { events.push(...(JSON.parse(r.postData() ?? '{}').e ?? [])); } catch { /* шматок запису rrweb */ }
    });
    const je = () => events.filter((e) => e.k === 'je').map((e) => `${e.src} ${e.m}`);
    await page.goto('/');
    await page.evaluate(() => {
      (document.getElementById('heroSearch') as HTMLFormElement).requestSubmit();
      Promise.reject(new TypeError('Load failed'));
      Promise.reject();                 // 27.11: порожня причина при відході — теж без je
      Promise.reject(null);
      Promise.reject('');
      Promise.reject(new Error('marker після submit'));
    });
    // уміє сказати «так»: інша помилка промісу після submit — je як раніше
    await expect.poll(je, { timeout: 8000 }).toContain('promise marker після submit');
    expect(je(), 'обрив при відході — без je').not.toContain('promise Load failed');
    for (const m of ['promise undefined', 'promise null', 'promise ']) {
      expect(je(), 'порожня причина при відході — без je').not.toContain(m);
    }

    await page.goto('/');
    events.length = 0;
    await page.evaluate(() => { Promise.reject(new TypeError('Load failed')); Promise.reject(); });
    await expect.poll(je, { timeout: 8000 }).toContain('promise Load failed');
    await expect.poll(je, { timeout: 8000 }).toContain('promise undefined');
  });

  // 02.12: гість на «/» вибрав дати, головна почала /api/quote і одразу пішла на квартиру через
  // location.href; WebKit обірвав читання відповіді причиною NotReadableError «The I/O read operation
  // failed.» — текст у NET був, імені в умові не було, і сторож отримав je. Chromium такої причини
  // не дає, тому підкладаємо її самі, поки перехід уже почався, а стара сторінка ще жива.
  test('обрив читання (NotReadableError) при переході з головної — без je, на живій сторінці — je', async ({ page, request }) => {
    test.skip(IS_LIVE, 'live: потрібна ніч, зайнята в A і вільна в B, — є лише в даних підміни');
    const events: any[] = [];
    page.on('request', (r) => {
      if (new URL(r.url()).pathname !== '/t') return;
      try { events.push(...(JSON.parse(r.postData() ?? '{}').e ?? [])); } catch { /* шматок запису rrweb */ }
    });
    const je = () => events.filter((e) => e.k === 'je').map((e) => `${e.src} ${e.m}`);
    const IO = 'promise The I/O read operation failed.';
    // варіант 27.11: ім'я на початку тексту — і в message, і коли причина — рядок (String(помилки))
    const IO_NAMED = 'promise NotReadableError: The I/O read operation failed.';
    const reject = () => {
      Promise.reject(new DOMException('The I/O read operation failed.', 'NotReadableError'));
      Promise.reject(new DOMException('NotReadableError: The I/O read operation failed.', 'NotReadableError'));
      Promise.reject('NotReadableError: The I/O read operation failed.');
      Promise.reject(new Error('marker'));
    };
    // жива сторінка: той самий обрив — je, як раніше
    await page.goto('/');
    await page.evaluate(reject);
    await expect.poll(je, { timeout: 8000 }).toContain('promise marker');
    expect(je().filter((m) => m === IO), 'жива сторінка: обрив — je').toHaveLength(1);
    expect(je().filter((m) => m === IO_NAMED), 'жива сторінка: обидва варіанти з іменем — je').toHaveLength(2);

    // відхід: вільна лише B → головна сама йде на її сторінку; перехід висить
    const a = (await availability(request, APT_A))[0];
    const stay = { ci: a.from, co: addDays(a.from, 1) };
    expect(stayBlocked(await availability(request, APT_B), stay), 'B вільна в ніч зайнятості A').toBe(false);
    let open = () => {};
    const gate = new Promise<void>((r) => { open = r; });
    await page.route((u) => u.pathname === `/apartment/${APT_B}`, async (route) => { await gate; await route.fallback(); });
    await page.goto('/');
    events.length = 0;
    const nav =page.waitForRequest((r) => new URL(r.url()).pathname === `/apartment/${APT_B}`);
    // 02.12: головна більше не починає /api/quote перед переходом (смока 02), тож причину кладемо самі —
    // одразу за початком переходу (beforeunload від location.href), поки стара сторінка ще жива
    await page.evaluate((fn) => {
      window.addEventListener('beforeunload', () => { setTimeout(new Function(`(${fn})()`) as () => void, 0); });
    }, reject.toString());
    await page.evaluate(([ci, co]) => {
      const set = (id: string, d: string) => (document.getElementById(id) as any)._flatpickr.setDate(d, true);
      set('hs-checkin', ci); set('hs-checkout', co);
      (document.getElementById('heroSearch') as HTMLFormElement).requestSubmit();
    }, [stay.ci, stay.co]);
    await nav;                          // location.href спрацював, стара сторінка ще жива
    // уміє сказати «так»: інша помилка в ту саму мить доходить (пакет іде сам за 4 с, перехід ще висить)
    await expect.poll(je, { timeout: 8000 }).toContain('promise marker');
    expect(je(), 'обрив читання при відході — без je').not.toContain(IO);
    expect(je(), 'обрив з іменем на початку тексту при відході — без je').not.toContain(IO_NAMED);
    open();
    await page.waitForURL((u) => u.pathname === `/apartment/${APT_B}`);
  });

  test.describe('палець', () => {
    test.use({ hasTouch: true, isMobile: true, viewport: { width: 390, height: 844 } });
    // 30.10, гіпотеза (б) з розбору (14): Flatpickr відкривається поверх поля ще до click, тож click
    // приходить спільному предку — BODY, а DOM уже змінився, і сторож писав dd «html>body».
    // Ціль тепер — від pointerdown.
    test('тап по полю дати hero — клік по полю, а не по body, і не мертвий', async ({ page, jsErrors }) => {
      const events: any[] = [];
      page.on('request', (r) => {
        if (new URL(r.url()).pathname !== '/t') return;
        try { events.push(...(JSON.parse(r.postData() ?? '{}').e ?? [])); } catch { /* шматок запису rrweb */ }
      });
      await page.goto('/');
      await page.locator('#hs-checkin').tap();
      await expect(page.locator('.flatpickr-calendar.open')).toHaveCount(1);
      await expect.poll(() => events.filter((e) => e.k === 'c').length, { timeout: 8000 }).toBeGreaterThan(0);
      await page.waitForTimeout(1500);   // сторож мертвого кліку — 1 с
      await page.evaluate(() => window.dispatchEvent(new Event('pagehide')));
      await expect.poll(() => events.filter((e) => e.k === 'sc').length, { timeout: 4000 }).toBeGreaterThan(0);
      expect(events.filter((e) => e.k === 'c').map((e) => e.s)).toEqual(['input#hs-checkin']);
      expect(events.filter((e) => e.k === 'dd' || e.k === 'dx'), 'тап по полю, що відкрило календар, — не мертвий').toEqual([]);
      expect(jsErrors).toEqual([]);
    });
  });
});
