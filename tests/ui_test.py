"""Автотест VAWT Advisor і передачі результату в калькулятор TCO резервного живлення.

Запуск із кореня репозиторію (поруч має лежати репозиторій tco-backup-power):
    pip install playwright && python -m playwright install chromium
    python tests/ui_test.py            # інша папка: TCO_DIR=/шлях/до/tco-backup-power

Обидва застосунки відкриваються під адресою vlgook.github.io з файлів на диску, бо передача йде через спільне
сховище браузера. Інтернету тест не використовує: погодинний вітер підставний, карта не перевіряється.
Код виходу 0 – усі перевірки пройшли, 1 – є провали.
"""
import datetime, json, math, os, re, sys
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TCO = os.environ.get('TCO_DIR') or os.path.join(os.path.dirname(ROOT), 'tco-backup-power')
SITE = 'https://vlgook.github.io/'
APPS = {'vawt-advisor/': ROOT, 'tco-backup-power/': TCO}
# генерація однієї турбіни за рік, кВт·год, при типових параметрах (4 м/с, вісь 13,65 м, 3 турбіни); версія 8.0
GOLDEN = {'dragon1000': 1748, 'dragon1000plus': 1748, 'dragonhybrid': 1748, 'dragon1500plus': 2557}
R = []

if not os.path.isfile(os.path.join(TCO, 'index.html')):
    sys.exit(f'Немає репозиторію tco-backup-power у {TCO}. Вкажіть папку в TCO_DIR.')


def ok(name, cond, info=''):
    R.append(bool(cond))
    print('OK  ' if cond else 'FAIL', name, '' if cond else f'– {info}')


def site(route):
    path = route.request.url[len(SITE):].split('?')[0]
    if path in APPS:
        route.fulfill(path=os.path.join(APPS[path], 'index.html'), content_type='text/html; charset=utf-8')
    else:
        route.fulfill(status=404)


def era5():
    """10 років погодинного вітру: добові й сезонні коливання та тихі тижні."""
    st = int(datetime.datetime(2015, 1, 1, tzinfo=datetime.timezone.utc).timestamp()); n = 87672
    v = [round(max(0, 5 + 2 * math.sin(i / 61) + math.sin(i / 24 * 2 * math.pi) + 1.5 * math.cos(i / 8766 * 2 * math.pi)), 2) for i in range(n)]
    return json.dumps({'hourly': {'time': [st + i * 3600 for i in range(n)], 'wind_speed_10m': v}})


def num(s):
    return float(re.sub(r'\s', '', s).replace(',', '.'))


def field(pg, a):
    return pg.locator(f'[data-in="{a}"]').input_value()


def calc(pg):
    pg.click('#nav-params'); pg.click('#calc-btn')


def last(pg, key='tco_vawt_last'):
    return json.loads(pg.evaluate('k => localStorage.getItem(k)', key) or 'null')


with sync_playwright() as p:
    b = p.chromium.launch(executable_path=os.environ.get('CHROME') or None, args=['--no-sandbox', '--host-resolver-rules=MAP * ~NOTFOUND'])
    ctx = b.new_context(accept_downloads=True, viewport={'width': 1300, 'height': 900})
    wind = era5()
    ctx.route('**/*', lambda r: r.abort())
    ctx.route(SITE + '**', site)
    ctx.route('**/archive-api.open-meteo.com/**', lambda r: r.fulfill(content_type='application/json', body=wind) if 'wind_speed' in r.request.url else r.abort())
    errs = []
    ctx.on('weberror', lambda e: errs.append(str(e.error)))

    # 1 проєкт у TCO відкриває Advisor
    tco = ctx.new_page(); tco.goto(SITE + 'tco-backup-power/')
    tco.click('#startok'); tco.click('[data-tab="p_in"]')
    tco.evaluate("document.querySelectorAll('details').forEach(d => d.open = true)")
    pid = re.search(r'tco=([a-z0-9]+)', tco.get_attribute('#vopen', 'href')).group(1)
    with ctx.expect_page() as w: tco.click('#vopen')
    adv = w.value
    adv.click('#disclaimer-overlay button')
    ok('Advisor відкрився з проєкту і отримав його номер та точку', adv.evaluate('window.tcoPid') == pid and adv.evaluate('wmPending && wmPending.lat') is not None)

    # 2 генерація
    for key, e1 in GOLDEN.items():
        adv.click('#nav-params'); adv.select_option('#turb_mode', key); calc(adv); r = last(adv)
        ok(f'{key}: генерація {e1} кВт·год на рік', round(r['e1']) == e1, r['e1'])
        ok(f'{key}: сезони в сумі дають рік', abs(sum(r['q']) - r['e1']) < 0.01, r['q'])
        ok(f'{key}: на екрані те саме число', num(adv.locator('#r_e1').text_content()) == e1, adv.locator('#r_e1').text_content())

    # 3 передача в TCO: Dragon 1500+, 5 м/с, вісь 12 м
    adv.click('#nav-params'); adv.select_option('#turb_mode', 'dragon1500plus'); adv.fill('#v_mean', '5'); adv.fill('#h_turb', '12'); calc(adv)
    r = last(adv)
    ok('сильніший вітер дає більше', r['e1'] > GOLDEN['dragon1500plus'], r['e1'])
    ok('результат записано саме для цього проєкту', last(adv, 'tco_vawt_last_' + pid) == r)
    ok('формат, який читає TCO', r['v'] == 1 and len(r['q']) == 4 and len(r['curve']) == 61 and r['curve'][0] == 0 and max(r['curve']) == 1496 and r['kch'] == 1, r)
    tco.bring_to_front(); tco.wait_for_function("document.querySelector('#vtable').textContent.includes('Зима')")
    msg = tco.inner_text('#vmsg')
    ok('TCO показує модель, вітер і висоту з Advisor', all(s in msg for s in ('Dospel Dragon 1500+', '5,0 м/с', '12 м')) and 'іншому об’єкту' not in msg, msg)
    shown = [num(tco.locator('#vtable tr').nth(i + 1).locator('td').first.inner_text()) for i in range(4)]
    ok('TCO показує ті самі числа за сезонами', shown == [round(x) for x in r['q']], shown)
    before = [field(tco, a) for a in ('E15', 'E16', 'E17', 'E18')]
    tco.click('#vfill')
    after = [num(field(tco, a)) for a in ('E15', 'E16', 'E17', 'E18')]
    ok('кнопка переносить генерацію в розрахунок', after == shown and [num(x) for x in before] != after, after)
    ok('кнопка переносить модель і потужність', field(tco, 'B52') == 'Dospel Dragon 1500+' and num(field(tco, 'B53')) == 1.5, [field(tco, 'B52'), field(tco, 'B53')])
    tco.click('#wget'); tco.wait_for_function("/У 9 із 10|Не вдалося/.test(document.querySelector('#wmsg').textContent)")
    msg = tco.inner_text('#wmsg')
    ok('частку вітру TCO рахує за кривою з Advisor', 'крива Dospel Dragon 1500+' in msg and '5 м/с' in msg, msg)

    # 4 чужий проєкт
    ctx2 = tco.evaluate("k => { const v = localStorage.getItem(k); localStorage.removeItem(k); return !!v; }", 'tco_vawt_last_' + pid)
    tco.reload(); tco.click('[data-tab="p_in"]')
    ok('результат не з цього проєкту: TCO попереджає', ctx2 and 'іншому об’єкту' in tco.locator('#vmsg').text_content(), tco.locator('#vmsg').text_content())

    # 5 помилка вводу, перезапуск, англійська
    adv.bring_to_front(); adv.click('#nav-params'); at = last(adv)['at']
    adv.fill('#v_mean', '99'); adv.evaluate('calculate()')
    ok('неможливий вітер не рахується і не йде в TCO', last(adv)['at'] == at and adv.is_visible('#val-banner'))
    adv.reload()
    ok('після перезапуску параметри на місці', (adv.input_value('#turb_mode'), num(adv.input_value('#v_mean')), num(adv.input_value('#h_turb'))) == ('dragon1500plus', 5, 12))
    adv.click('#lang-en'); calc(adv)
    ok('англійською результат той самий', last(adv)['q'] == r['q'] and last(adv)['model'] == r['model'], last(adv))

    # 6 усі налаштування переживають перезапуск, файл і порівняння
    adv.click('#lang-ua')
    EXTRA = {'install_type': 'pole', 'grid_type': 'offgrid', 'vat_pct': '20', 'offgrid_cost': '7.5', 'capex_eq': '300000', 'wind_mu': '60', 'sc_cons_v': '0.85', 'sc_opt_t': '1.35'}
    KEEP = "Object.fromEntries([...document.querySelectorAll('input[type=number],input[type=hidden],select')].filter(e => e.id).map(e => [e.id, isFinite(e.value) ? +e.value : e.value]))"
    OUT = "[calcData.E_total, calcData.fin.npv, calcData.sc.cons.fin.npv, calcData.sc.opt.fin.npv]"
    SYNC = "document.querySelector('#kappa_btn_3').classList.contains('active') && !document.querySelector('#kappa_btn_5').classList.contains('active') && document.querySelector('#offgrid_cost_field').style.display === 'block' && document.querySelector('#channel_section').classList.contains('dim')"
    DEFAULTS = "() => { localStorage.removeItem('d1k_v70_params'); }"

    def put(pg, vals):
        pg.evaluate("""o => { for (const k in o) { const e = document.getElementById(k); e.value = o[k];
            for (const t of ['input', 'change']) e.dispatchEvent(new Event(t, {bubbles: true})); } setKappa(3, kappa_btn_3); calculate(); }""", vals)

    put(adv, EXTRA); keep, out = adv.evaluate(KEEP), adv.evaluate(OUT)
    with adv.expect_download() as d: adv.evaluate('saveCalcJSON()')
    file = d.value.path()
    adv.evaluate('pinCurrentVariant()'); adv.wait_for_function("getCompareSlots().length === 1")
    adv.reload()
    now = adv.evaluate(KEEP)
    ok('перезапуск: усі поля на місці', now == keep, {k: (v, now[k]) for k, v in keep.items() if now[k] != v})
    ok('перезапуск: генерація, NPV і сценарії ті самі', adv.evaluate(OUT) == out, [out, adv.evaluate(OUT)])
    ok('перезапуск: кнопка κ і поле вартості АКБ відповідають налаштуванням', adv.evaluate(SYNC))
    for name, load in (('файл', lambda: adv.set_input_files('#load-calc-input', file)), ('порівняння', lambda: adv.evaluate('loadCompareSlot(0)'))):
        adv.evaluate(DEFAULTS); adv.reload()
        ok(f'{name}: перед відкриттям типові значення', adv.input_value('#grid_type') == 'grid' and adv.evaluate(OUT) != out)
        load(); adv.wait_for_timeout(700)
        ok(f'{name}: розрахунок відкрився таким самим', adv.evaluate(KEEP) == keep and adv.evaluate(OUT) == out, [out, adv.evaluate(OUT)])
        ok(f'{name}: кнопка κ і поле вартості АКБ відповідають налаштуванням', adv.evaluate(SYNC))
    # параметри, збережені версією, яка ще не знала цих полів
    adv.evaluate("k => { const p = JSON.parse(localStorage.d1k_v70_params); k.forEach(x => delete p[x]); localStorage.d1k_v70_params = JSON.stringify(p); }",
                 ['install_type', 'grid_type', 'vat_pct', 'offgrid_cost', 'sc_cons_v', 'sc_opt_t'])
    adv.reload()
    ok('старе збереження відкривається', (adv.input_value('#capex_eq'), adv.input_value('#grid_type'), adv.input_value('#wind_kappa')) == ('300000', 'grid', '3'))

    ok('немає помилок JS', not errs, errs[:3])
    b.close()
print(f'\n{len(R)} перевірок, провалів: {R.count(False)}')
sys.exit(0 if all(R) else 1)
