"""SafeSurf web cabinet + Telegram Mini App.

Lightweight aiohttp app served behind nginx under /cabinet/.
Reads the shop's .env and sqlite DB, queries the 3X-UI KIT panel API.

Endpoints:
    GET /healthz          - liveness probe
    GET /u/{vpn_id}       - cabinet page by secret subscription id
    GET /app              - Telegram Mini App entry (initData auth)
"""

import hashlib
import hmac
import json
import logging
import os
import sqlite3
import time
import urllib.parse
from pathlib import Path
from string import Template

from aiohttp import ClientSession, ClientTimeout, TCPConnector, web

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(name)s | %(levelname)s | %(message)s",
)
logger = logging.getLogger("safesurf-cabinet")

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "app" / "data"

ENV_FILE = Path(os.environ.get("ENV_FILE", BASE_DIR / ".env"))

PAGE = Template("""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>SafeSurf — Личный кабинет</title>
<style>
  :root { --bg:#0e1621; --card:#17212b; --accent:#2b5278; --green:#3fc06a;
          --red:#e05c5c; --text:#f5f5f5; --muted:#7d8b99; }
  * { box-sizing:border-box; margin:0; padding:0; }
  body { background:var(--bg); color:var(--text);
         font-family:-apple-system,'Segoe UI',Roboto,Arial,sans-serif;
         min-height:100vh; display:flex; justify-content:center; padding:20px 14px; }
  .wrap { width:100%; max-width:480px; }
  .head { text-align:center; margin:8px 0 20px; }
  .logo { font-size:32px; font-weight:800; letter-spacing:1px;
          background:linear-gradient(90deg,#4ea4f6,#3fc06a);
          -webkit-background-clip:text; background-clip:text; color:transparent; }
  .sub { color:var(--muted); font-size:14px; margin-top:4px; }
  .card { background:var(--card); border-radius:16px; padding:18px; margin-bottom:14px; }
  .row { display:flex; justify-content:space-between; align-items:center;
         padding:8px 0; font-size:15px; }
  .row .k { color:var(--muted); }
  .badge { padding:4px 12px; border-radius:12px; font-size:13px; font-weight:600; }
  .ok { background:rgba(63,192,106,.15); color:var(--green); }
  .bad { background:rgba(224,92,92,.15); color:var(--red); }
  .bar { height:8px; background:#0e1621; border-radius:6px; overflow:hidden; margin-top:10px; }
  .bar > div { height:100%; background:linear-gradient(90deg,#4ea4f6,#3fc06a); }
  .days { color:var(--muted); font-size:13px; margin-top:6px; }
  .linkrow { display:flex; gap:8px; margin-top:10px; }
  input.field { flex:1; background:#0e1621; border:1px solid #2b3a4a; color:var(--text);
               border-radius:10px; padding:10px 12px; font-size:13px; min-width:0; }
  button { border:none; border-radius:10px; padding:10px 16px; font-size:14px;
           font-weight:600; cursor:pointer; }
  .copy { background:var(--accent); color:#fff; white-space:nowrap; }
  .extend { display:block; width:100%; background:linear-gradient(90deg,#4ea4f6,#3fc06a);
            color:#062a12; font-size:16px; padding:14px; margin-top:4px; }
  .hint { color:var(--muted); font-size:12.5px; line-height:1.55; margin-top:10px; }
  #qr { display:flex; justify-content:center; padding:14px 0 4px; }
  #qr img, #qr canvas { border-radius:12px; }
  .apps { display:flex; flex-wrap:wrap; gap:8px; margin-top:10px; }
  .apps a { background:#0e1621; border:1px solid #2b3a4a; color:#7db8f0;
            text-decoration:none; font-size:13px; padding:7px 12px; border-radius:10px; }
  .center { text-align:center; }
</style>
</head>
<body>
<div class="wrap">
  <div class="head">
    <div class="logo">SafeSurf</div>
    <div class="sub">Личный кабинет VPN</div>
  </div>

  <div class="card">
    <div class="row"><span class="k">Пользователь</span><span>$name</span></div>
    <div class="row"><span class="k">Статус</span><span class="badge $status_class">$status</span></div>
    $expiry_row
    $days_row
    $traffic_row
  </div>

  $subscription_block

  <div class="card">
    <div class="k" style="color:var(--muted);font-size:14px;">Приложения для подключения</div>
    <div class="apps">
      <a href="https://play.google.com/store/apps/details?id=com.v2ray.ang" target="_blank">Android · v2rayNG</a>
      <a href="https://apps.apple.com/app/id6445966798" target="_blank">iOS · V2Box</a>
      <a href="https://github.com/2dust/v2rayN/releases" target="_blank">Windows · v2rayN</a>
      <a href="https://github.com/MatsuriDayo/nekoray/releases" target="_blank">ПК · NekoRay</a>
    </div>
    <div class="hint">Установите приложение, скопируйте ссылку подписки выше
    (или отсканируйте QR-код) и добавьте её в разделе подписок.</div>
  </div>

  <a class="extend" style="text-decoration:none;text-align:center;" href="$extend_url">
    ⭐ Продлить подписку
  </a>
  <div class="hint center" style="margin-top:12px;">
    Поддержка: <a style="color:#7db8f0;" href="https://t.me/$bot_username">@$bot_username</a>
  </div>
</div>
$qr_script
</body>
</html>
""")

PAGE_NO_SUB = Template("""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>SafeSurf — Личный кабинет</title>
<style>
  body { background:#0e1621; color:#f5f5f5; min-height:100vh; display:flex;
         align-items:center; justify-content:center; padding:20px;
         font-family:-apple-system,'Segoe UI',Roboto,Arial,sans-serif; }
  .card { background:#17212b; border-radius:16px; padding:28px; max-width:420px;
          width:100%; text-align:center; }
  .logo { font-size:28px; font-weight:800;
          background:linear-gradient(90deg,#4ea4f6,#3fc06a);
          -webkit-background-clip:text; background-clip:text; color:transparent; }
  p { color:#7d8b99; margin:14px 0 20px; line-height:1.5; }
  a.btn { display:block; background:linear-gradient(90deg,#4ea4f6,#3fc06a);
          color:#062a12; font-weight:700; text-decoration:none;
          padding:14px; border-radius:12px; font-size:16px; }
</style>
</head>
<body>
  <div class="card">
    <div class="logo">SafeSurf</div>
    <p>$message</p>
    <a class="btn" href="https://t.me/$bot_username">Открыть бота</a>
  </div>
</body>
</html>
""")

QR_SCRIPT = Template("""
<script src="https://cdnjs.cloudflare.com/ajax/libs/qrcodejs/1.0.0/qrcode.min.js"></script>
<script>
  new QRCode(document.getElementById("qr"), {
    text: "$sub_link", width: 180, height: 180,
    colorDark: "#17212b", colorLight: "#ffffff",
  });
  document.querySelectorAll(".copy").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var input = document.getElementById(btn.dataset.target);
      input.select();
      navigator.clipboard.writeText(input.value).then(function () {
        btn.textContent = "✓";
        setTimeout(function () { btn.textContent = "Копировать"; }, 1500);
      });
    });
  });
</script>
""")

WEBAPP_SCRIPT = """
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<script>
  if (window.Telegram && Telegram.WebApp) {
    Telegram.WebApp.ready();
    Telegram.WebApp.expand();
    Telegram.WebApp.setHeaderColor("#0e1621");
    Telegram.WebApp.setBackgroundColor("#0e1621");
  }
</script>
"""

APP_BOOTSTRAP = Template("""<!DOCTYPE html>
<html lang="ru">
<head><meta charset="utf-8"><title>SafeSurf</title></head>
<body style="background:#0e1621;color:#7d8b99;display:flex;min-height:100vh;
             align-items:center;justify-content:center;font-family:sans-serif;">
  <div>Загрузка кабинета…</div>
  <script src="https://telegram.org/js/telegram-web-app.js"></script>
  <script>
    var initData = (window.Telegram && Telegram.WebApp) ? Telegram.WebApp.initData : "";
    fetch(location.pathname, {
      method: "POST",
      headers: {"Content-Type": "application/x-www-form-urlencoded"},
      body: "initData=" + encodeURIComponent(initData)
    }).then(function (response) { return response.text(); }).then(function (html) {
      document.open(); document.write(html); document.close();
    }).catch(function () {
      document.body.innerHTML = "<div>Ошибка загрузки. Попробуйте позже.</div>";
    });
  </script>
</body>
</html>
""")


def load_env(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                env[key.strip()] = value.strip().strip('"').strip("'")
    return env


ENV = load_env(ENV_FILE)

BOT_TOKEN = ENV.get("BOT_TOKEN", "")
BOT_USERNAME = ENV.get("BOT_CABINET_BOT_USERNAME", "safe_surfbot")
XUI_TOKEN = ENV.get("XUI_TOKEN", "")
PUBLIC_HOST = ENV.get("XUI_PUBLIC_HOST", "")
SUBSCRIPTION_PORT = int(ENV.get("XUI_SUBSCRIPTION_PORT", "443"))
SUBSCRIPTION_PATH = ENV.get("XUI_SUBSCRIPTION_PATH", "/user/")
DB_PATH = DATA_DIR / f"{ENV.get('DB_NAME', 'bot_database')}.sqlite3"

SESSION: ClientSession | None = None
CLIENTS_CACHE: dict[str, tuple[float, list[dict]]] = {}
BOT_USERNAME_RESOLVED_AT = 0.0


def subscription_url(vpn_id: str) -> str:
    base = PUBLIC_HOST.rstrip("/")
    url = f"{base}:{SUBSCRIPTION_PORT}{SUBSCRIPTION_PATH}{vpn_id}"
    return url


async def get_session() -> ClientSession:
    global SESSION
    if SESSION is None or SESSION.closed:
        SESSION = ClientSession(
            connector=TCPConnector(ssl=False, limit=10),
            timeout=ClientTimeout(total=15),
        )
    return SESSION


async def resolve_bot_username() -> str:
    global BOT_USERNAME, BOT_USERNAME_RESOLVED_AT
    if time.time() - BOT_USERNAME_RESOLVED_AT < 3600 or not BOT_TOKEN:
        return BOT_USERNAME
    try:
        session = await get_session()
        async with session.get(
            f"https://api.telegram.org/bot{BOT_TOKEN}/getMe"
        ) as response:
            body = await response.json()
            if body.get("ok"):
                BOT_USERNAME = body["result"].get("username", BOT_USERNAME)
    except Exception as exception:
        logger.warning(f"getMe failed: {exception}")
    BOT_USERNAME_RESOLVED_AT = time.time()
    return BOT_USERNAME


def db_query(sql: str, params: tuple = ()) -> list[tuple]:
    connection = sqlite3.connect(DB_PATH)
    try:
        return connection.execute(sql, params).fetchall()
    finally:
        connection.close()


def find_user_by_vpn_id(vpn_id: str) -> tuple | None:
    rows = db_query(
        "SELECT tg_id, first_name, username FROM users WHERE vpn_id = ?", (vpn_id,)
    )
    return rows[0] if rows else None


def find_user_by_tg_id(tg_id: int) -> tuple | None:
    rows = db_query(
        "SELECT tg_id, first_name, username, vpn_id FROM users WHERE tg_id = ?", (tg_id,)
    )
    return rows[0] if rows else None


def panel_hosts() -> list[str]:
    rows = db_query("SELECT host FROM servers WHERE online = 1")
    if not rows:
        rows = db_query("SELECT host FROM servers")
    return [row[0] for row in rows]


async def panel_client_stats(host: str) -> list[dict]:
    """Per-client stat entries aggregated across all inbounds."""
    cached = CLIENTS_CACHE.get(host)
    if cached and time.time() - cached[0] < 30:
        return cached[1]
    session = await get_session()
    try:
        async with session.get(
            f"{host.rstrip('/')}/panel/api/inbounds/list",
            headers={"Authorization": f"Bearer {XUI_TOKEN}", "Accept": "application/json"},
        ) as response:
            body = await response.json()
            entries: list[dict] = []
            for inbound in body.get("obj") or []:
                stats = inbound.get("clientStats") or []
                entries.extend(stats)
            CLIENTS_CACHE[host] = (time.time(), entries)
            return entries
    except Exception as exception:
        logger.error(f"Panel inbounds/list failed for {host}: {exception}")
        return cached[1] if cached else []


async def client_stats(tg_id: int) -> dict | None:
    entries = [
        entry
        for host in panel_hosts()
        for entry in await panel_client_stats(host)
        if entry.get("email") == str(tg_id)
    ]
    if not entries:
        return None
    now_ms = int(time.time() * 1000)
    return {
        "enable": any(e.get("enable") for e in entries),
        "online": any((e.get("lastOnline") or 0) > now_ms - 300_000 for e in entries),
        "expiry_time": max(e.get("expiryTime") or 0 for e in entries),
        "up": sum(e.get("up") or 0 for e in entries),
        "down": sum(e.get("down") or 0 for e in entries),
    }


def validate_init_data(init_data: str) -> dict | None:
    """Validate Telegram WebApp initData, return user dict or None."""
    if not BOT_TOKEN:
        return None
    try:
        parsed = dict(urllib.parse.parse_qsl(init_data, keep_blank_values=True))
        received_hash = parsed.pop("hash")
        data_check_string = "\n".join(
            f"{key}={value}" for key, value in sorted(parsed.items())
        )
        secret = hmac.new(
            b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256
        ).digest()
        calculated = hmac.new(
            secret, data_check_string.encode(), hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(calculated, received_hash):
            return None
        if time.time() - int(parsed.get("auth_date", 0)) > 86400:
            return None
        return json.loads(parsed["user"])
    except Exception:
        return None


def format_traffic(stats: dict) -> str:
    total = (stats["up"] + stats["down"]) / (1024**3)
    return f"{total:.1f} ГБ"


def render_cabinet_html(
    name: str, stats: dict | None, vpn_id: str, bot_username: str, webapp: bool
) -> str:
    if stats is None:
        return PAGE_NO_SUB.substitute(
            message="Активная подписка не найдена. Оформите её в боте — это займёт минуту.",
            bot_username=bot_username,
        )

    now_ms = int(time.time() * 1000)
    expiry_ms = stats["expiry_time"]
    unlimited = expiry_ms <= 0
    active = stats["enable"] and (unlimited or expiry_ms > now_ms)

    if active:
        status, status_class = ("Активна", "ok") if not stats["online"] else ("Активна · онлайн", "ok")
    else:
        status, status_class = ("Истекла" if expiry_ms > 0 else "Отключена", "bad")

    if unlimited:
        expiry_row = '<div class="row"><span class="k">Оплачено до</span><span>бессрочно</span></div>'
        days_row = ""
        progress = 100
    else:
        expiry = time.strftime("%d.%m.%Y", time.localtime(expiry_ms / 1000))
        days_left = max(0, (expiry_ms - now_ms) // 86400000)
        period = 30
        progress = max(0, min(100, int(days_left / period * 100)))
        expiry_row = (
            f'<div class="row"><span class="k">Оплачено до</span><span>{expiry}</span></div>'
        )
        days_row = (
            f'<div class="days">Осталось дней: {days_left}</div>'
            f'<div class="bar"><div style="width:{progress}%"></div></div>'
        )

    traffic_row = (
        f'<div class="row"><span class="k">Трафик</span>'
        f"<span>{format_traffic(stats)}</span></div>"
    )

    sub_link = subscription_url(vpn_id)
    subscription_block = f"""
  <div class="card">
    <div class="k" style="color:var(--muted);font-size:14px;">Ссылка подписки</div>
    <div class="linkrow">
      <input class="field" id="sub" readonly value="{sub_link}">
      <button class="copy" data-target="sub">Копировать</button>
    </div>
    <div id="qr"></div>
  </div>"""

    page = PAGE.substitute(
        name=name,
        status=status,
        status_class=status_class,
        expiry_row=expiry_row,
        days_row=days_row,
        traffic_row=traffic_row,
        subscription_block=subscription_block,
        extend_url=f"https://t.me/{bot_username}",
        bot_username=bot_username,
        qr_script=QR_SCRIPT.substitute(sub_link=sub_link),
    )
    if webapp:
        page = page.replace("</body>", WEBAPP_SCRIPT + "\n</body>")
    return page


async def handle_healthz(request: web.Request) -> web.Response:
    hosts = panel_hosts()
    clients = 0
    for host in hosts:
        clients += len(await panel_client_stats(host))
    return web.json_response(
        {"ok": True, "panel_hosts": len(hosts), "panel_client_stats": clients}
    )


async def handle_user_page(request: web.Request) -> web.Response:
    vpn_id = request.match_info["vpn_id"]
    user = find_user_by_vpn_id(vpn_id)
    bot_username = await resolve_bot_username()
    if not user:
        return web.Response(
            text=PAGE_NO_SUB.substitute(
                message="Пользователь не найден. Откройте кабинет из профиля бота.",
                bot_username=bot_username,
            ),
            content_type="text/html",
        )
    tg_id, first_name, _username = user
    stats = await client_stats(tg_id)
    return web.Response(
        text=render_cabinet_html(first_name, stats, vpn_id, bot_username, webapp=False),
        content_type="text/html",
    )


async def handle_mini_app(request: web.Request) -> web.Response:
    # GET: serve the bootstrap loader. Telegram WebView on mobile strips the
    # Referer header, so the loader posts initData (available via JS) back
    # to this endpoint, and we render the cabinet into the response.
    if request.method == "GET":
        return web.Response(text=APP_BOOTSTRAP.substitute(), content_type="text/html")

    bot_username = await resolve_bot_username()
    init_data = ""

    # Telegram WebApp passes auth data in the Referer query string.
    referer = request.headers.get("Referer", "")
    if referer:
        try:
            referer_query = urllib.parse.parse_qs(
                urllib.parse.urlparse(referer).query
            )
            init_data = (referer_query.get("tgWebAppData") or [""])[0]
        except Exception:
            init_data = ""

    if not init_data and request.method == "POST":
        try:
            body = await request.post()
            init_data = body.get("initData", "")
        except Exception:
            init_data = ""
    init_data = init_data or request.query.get("initData", "")

    user = validate_init_data(init_data) if init_data else None
    if not user:
        return web.Response(
            text=PAGE_NO_SUB.substitute(
                message="Откройте кабинет кнопкой в профиле бота — так вход подтверждается автоматически.",
                bot_username=bot_username,
            ),
            content_type="text/html",
        )

    row = find_user_by_tg_id(int(user["id"]))
    if not row:
        return web.Response(
            text=PAGE_NO_SUB.substitute(
                message="Профиль не найден. Нажмите /start в боте и возвращайтесь.",
                bot_username=bot_username,
            ),
            content_type="text/html",
        )
    tg_id, first_name, _username, vpn_id = row
    stats = await client_stats(tg_id)
    return web.Response(
        text=render_cabinet_html(first_name, stats, vpn_id, bot_username, webapp=True),
        content_type="text/html",
    )


async def handle_root(request: web.Request) -> web.Response:
    raise web.HTTPFound(f"https://t.me/{await resolve_bot_username()}")


def main() -> None:
    app = web.Application()
    app.router.add_get("/healthz", handle_healthz)
    app.router.add_get("/", handle_root)
    app.router.add_get("/u/{vpn_id}", handle_user_page)
    app.router.add_get("/app", handle_mini_app)
    app.router.add_post("/app", handle_mini_app)

    port = int(os.environ.get("CABINET_PORT", "8090"))
    logger.info(f"SafeSurf cabinet starting on 127.0.0.1:{port} (db: {DB_PATH})")
    web.run_app(app, host="127.0.0.1", port=port, print=None)


if __name__ == "__main__":
    main()
