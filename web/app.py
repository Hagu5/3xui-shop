"""SafeSurf web cabinet + Telegram Mini App.

Lightweight aiohttp app served behind nginx under /cabinet/.
Reads the shop's .env and sqlite DB, queries the 3X-UI KIT panel API.
UI follows the Bedolaga Cabinet visual language (dark bento cards).

Purchase flow: the cabinet creates a Cardlink bill itself, inserts a PENDING
transaction (payment_id="cardlink:<bill_id>") into the shared sqlite DB, and
the bot's Cardlink poller (1 min) picks it up and fulfills the order.

Endpoints:
    GET /healthz          - liveness probe
    GET /u/{vpn_id}       - cabinet page by secret subscription id
    GET /app              - Telegram Mini App entry (bootstrap loader)
    POST /app             - validates initData, returns cabinet HTML
    POST /buy             - create Cardlink bill for renewal/traffic (form post)
"""

import hashlib
import hmac
import json
import logging
import os
import sqlite3
import time
import urllib.parse
import uuid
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
  @property --border-angle { syntax: "<angle>"; initial-value: 0deg; inherits: false; }

  :root {
    --bg: #0a0f1a;
    --surface: rgba(15, 23, 42, 0.70);
    --surface-solid: rgba(10, 15, 26, 0.92);
    --border: rgba(51, 65, 85, 0.40);
    --border-strong: rgba(51, 65, 85, 0.60);
    --text: #f1f5f9;
    --muted: #94a3b8;
    --accent: #3b82f6;
    --accent-2: #60a5fa;
    --success: #22c55e;
    --urgent: #FFB800;
    --critical: #FF3B5C;
    --radius: 20px;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html { scrollbar-width: thin; scrollbar-color: rgba(51,65,85,.6) transparent; }
  body {
    background: var(--bg);
    color: var(--text);
    font-family: -apple-system, 'Segoe UI', Roboto, Arial, sans-serif;
    min-height: 100vh;
    display: flex; justify-content: center;
    padding: 24px 14px 48px;
    overflow-x: hidden;
  }

  /* Aurora background — drifting blurred blobs (Bedolaga Cabinet style) */
  .aurora { position: fixed; inset: 0; z-index: -1; overflow: hidden; pointer-events: none; }
  .aurora i {
    position: absolute; border-radius: 50%; filter: blur(90px); opacity: .45;
    animation: drift 22s ease-in-out infinite alternate;
  }
  .aurora i:nth-child(1) { width: 55vw; height: 55vw; left: -18vw; top: -22vw;
    background: radial-gradient(circle, rgba(37,99,235,.55), transparent 65%); }
  .aurora i:nth-child(2) { width: 48vw; height: 48vw; right: -16vw; top: -10vw;
    background: radial-gradient(circle, rgba(124,58,237,.35), transparent 65%);
    animation-delay: -8s; animation-duration: 26s; }
  .aurora i:nth-child(3) { width: 50vw; height: 50vw; left: 8vw; bottom: -28vw;
    background: radial-gradient(circle, rgba(34,197,94,.22), transparent 65%);
    animation-delay: -14s; animation-duration: 30s; }
  @keyframes drift {
    from { transform: translate(0, 0) scale(1); }
    to   { transform: translate(6vw, 4vw) scale(1.12); }
  }
  @media (prefers-reduced-motion: reduce) {
    .aurora i, .hero-border { animation: none !important; }
  }

  .wrap { width: 100%; max-width: 460px; }
  .head { text-align: center; margin: 12px 0 22px; }
  .logo {
    font-size: 32px; font-weight: 800; letter-spacing: -.02em;
    background: linear-gradient(90deg, #60a5fa, #22c55e, #60a5fa);
    background-size: 200% auto;
    -webkit-background-clip: text; background-clip: text; color: transparent;
    animation: logo-shine 6s linear infinite;
  }
  @keyframes logo-shine { to { background-position: 200% center; } }
  .sub { color: var(--muted); font-size: 13px; margin-top: 5px; letter-spacing: .04em; }

  .card {
    position: relative;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 22px 20px;
    margin-bottom: 16px;
    backdrop-filter: blur(16px);
    -webkit-backdrop-filter: blur(16px);
    box-shadow: 0 8px 32px rgba(0, 0, 0, .35);
  }

  /* Hero subscription card with rotating gradient border */
  .hero-border {
    border-radius: 24px; padding: 1.5px; margin-bottom: 16px;
    background: conic-gradient(
      from var(--border-angle),
      $zone_color 0%, rgba(51,65,85,.35) 28%, rgba(51,65,85,.35) 72%, $zone_color 100%
    );
    animation: border-rotate 5s linear infinite;
  }
  @keyframes border-rotate { to { --border-angle: 360deg; } }
  .hero-inner {
    background: var(--surface-solid);
    border-radius: 22.5px;
    padding: 24px 22px;
  }

  .zone-row { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; }
  .dot { width: 8px; height: 8px; border-radius: 50%; background: $zone_color;
    box-shadow: 0 0 10px $zone_color; }
  .zone-label {
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 11px; font-weight: 700; letter-spacing: .14em;
    text-transform: uppercase; color: $zone_color;
  }
  .badge {
    margin-left: auto;
    font-family: ui-monospace, Menlo, monospace;
    font-size: 10px; font-weight: 700; letter-spacing: .10em; text-transform: uppercase;
    border: 1px solid rgba(96,165,250,.35); color: var(--accent-2);
    background: rgba(59,130,246,.12);
    padding: 4px 10px; border-radius: 999px;
  }
  .card-title { font-size: 17px; font-weight: 700; letter-spacing: -.01em; }
  .big {
    font-size: 46px; font-weight: 800; letter-spacing: -.04em; line-height: 1.05;
    color: $zone_color; margin: 12px 0 4px;
    text-shadow: 0 0 30px rgba(0,0,0,.4);
  }
  .big small { font-size: 19px; font-weight: 600; color: var(--muted); }
  .muted { color: var(--muted); font-size: 13.5px; line-height: 1.5; }

  .bar { height: 9px; border-radius: 999px; background: rgba(51,65,85,.4);
    overflow: hidden; margin-top: 16px; }
  .bar > div { height: 100%; border-radius: 999px;
    background: linear-gradient(90deg, $zone_color, $zone_color 70%, rgba(255,255,255,.25));
    box-shadow: 0 0 12px $zone_color;
    width: $traffic_pct%; transition: width .7s cubic-bezier(.22,1,.36,1); }

  .meta { display: flex; justify-content: space-between; align-items: center; margin-top: 18px; gap: 8px; flex-wrap: wrap; }
  .pill {
    display: inline-flex; align-items: center; gap: 6px;
    font-size: 12.5px; color: var(--text);
    background: rgba(30, 41, 59, .60);
    border: 1px solid var(--border);
    padding: 7px 13px; border-radius: 999px;
  }
  .grid3 { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 10px; margin-bottom: 16px; }
  .mini { padding: 15px 12px; border-radius: 18px; margin-bottom: 0; }
  .mini .k { font-size: 11px; color: var(--muted); letter-spacing: .03em; }
  .mini .v { font-size: 17px; font-weight: 800; margin-top: 5px; letter-spacing: -.02em; }

  .linkrow { display: flex; gap: 8px; margin-top: 14px; }
  input.field {
    flex: 1; min-width: 0;
    background: rgba(10,15,26,.85); border: 1px solid var(--border-strong);
    color: var(--text); border-radius: 14px; padding: 12px 13px; font-size: 13px;
    transition: border-color .2s ease, box-shadow .2s ease;
  }
  input.field:focus { outline: none; border-color: rgba(96,165,250,.6);
    box-shadow: 0 0 0 3px rgba(59,130,246,.18); }
  button.act {
    border: none; border-radius: 14px; padding: 12px 18px;
    font-size: 13.5px; font-weight: 700; cursor: pointer;
    background: linear-gradient(135deg, #2563eb, #3b82f6 55%, #60a5fa);
    color: #fff; white-space: nowrap;
    box-shadow: 0 6px 20px rgba(37,99,235,.35);
    transition: transform .15s ease, filter .15s ease;
  }
  button.act:hover { transform: translateY(-1px); filter: brightness(1.1); }
  button.act:active { transform: scale(.97); }

  #qr { display: flex; justify-content: center; padding: 18px 0 8px; }
  #qr img, #qr canvas { border-radius: 18px; box-shadow: 0 8px 24px rgba(0,0,0,.4); }
  .apps { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 14px; }
  .apps a {
    background: rgba(30, 41, 59, .55); border: 1px solid var(--border);
    color: var(--accent-2); text-decoration: none; font-size: 12.5px;
    padding: 8px 14px; border-radius: 999px;
    transition: border-color .2s ease, background .2s ease;
  }
  .apps a:hover { border-color: rgba(96,165,250,.5); background: rgba(59,130,246,.15); }

  .buy-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-top: 16px; }
  button.buy {
    width: 100%;
    border: 1px solid var(--border-strong); border-radius: 16px;
    background: rgba(30, 41, 59, .55); color: var(--text);
    padding: 14px 8px; font-size: 13.5px; font-weight: 700; cursor: pointer;
    transition: border-color .18s ease, background .18s ease, transform .18s ease, box-shadow .18s ease;
  }
  button.buy:hover {
    border-color: rgba(96,165,250,.55); background: rgba(59,130,246,.16);
    transform: translateY(-1px); box-shadow: 0 8px 24px rgba(37,99,235,.25);
  }
  button.buy:active { transform: scale(.97); }
  button.buy .price { display: block; color: var(--muted); font-weight: 600; font-size: 12px; margin-top: 4px; }
  button.buy.primary {
    background: linear-gradient(135deg, #2563eb, #3b82f6 55%, #60a5fa);
    border: none; color: #fff;
    box-shadow: 0 8px 24px rgba(37,99,235,.4);
  }
  button.buy.primary .price { color: rgba(255,255,255,.85); }
  form { margin: 0; }

  .hist { margin-top: 12px; }
  .hist .row {
    display: flex; justify-content: space-between; align-items: center; gap: 8px;
    padding: 10px 2px; border-bottom: 1px solid rgba(51,65,85,.35);
    font-size: 12.5px;
  }
  .hist .row:last-child { border-bottom: none; }
  .hist .when { color: var(--muted); white-space: nowrap; }
  .hist .sum { font-weight: 700; white-space: nowrap; }
  .hist a { color: var(--accent-2); text-decoration: none; }
  .hist a:hover { text-decoration: underline; }

  .foot { text-align: center; margin-top: 20px; }
  .foot a { color: var(--accent-2); text-decoration: none; font-size: 13px; }
  .section-label {
    font-family: ui-monospace, Menlo, monospace; font-size: 11px; font-weight: 700;
    letter-spacing: .14em; text-transform: uppercase; color: var(--muted);
    margin: 0 0 6px 8px;
  }
  .ref-stats { display: flex; gap: 8px; margin-top: 14px; flex-wrap: wrap; }
</style>
</head>
<body>
<div class="aurora"><i></i><i></i><i></i></div>
<div class="wrap">
  <div class="head">
    <div class="logo">SafeSurf</div>
    <div class="sub">Личный кабинет</div>
  </div>

  <div class="section-label">Подписка</div>
  <div class="hero-border"><div class="hero-inner">
    <div class="zone-row">
      <div class="dot"></div>
      <span class="zone-label">$zone_label</span>
      <span class="badge">$status</span>
    </div>
    <div class="card-title">Использование трафика</div>
    <div class="big">$traffic_big</div>
    <div class="muted">$traffic_sub</div>
    <div class="bar"><div></div></div>
    <div class="meta">
      <span class="pill">📅 $expiry_text</span>
      <span class="pill">📱 Устройства: $devices_text</span>
      <span class="pill">🟢 $activity</span>
    </div>
  </div></div>

  <div class="grid3">
    <div class="card mini">
      <div class="k">Осталось дней</div>
      <div class="v">$days_left</div>
    </div>
    <div class="card mini">
      <div class="k">Скачано всего</div>
      <div class="v">$total_used</div>
    </div>
    <div class="card mini">
      <div class="k">Баланс</div>
      <div class="v">$balance ₽</div>
    </div>
  </div>

  <div class="section-label">Подключение</div>
  <div class="card">
    <div class="muted">Ссылка подписки — добавьте её в приложение:</div>
    <div class="linkrow">
      <input class="field" id="sub" readonly value="$sub_link">
      <button class="act copy" data-target="sub">Копировать</button>
    </div>
    <div id="qr"></div>
    <div class="apps">
      <a href="https://play.google.com/store/apps/details?id=com.v2ray.ang" target="_blank">Android · v2rayNG</a>
      <a href="https://apps.apple.com/app/id6445966798" target="_blank">iOS · V2Box</a>
      <a href="https://github.com/2dust/v2rayN/releases" target="_blank">Windows · v2rayN</a>
      <a href="https://github.com/MatsuriDayo/nekoray/releases" target="_blank">ПК · NekoRay</a>
    </div>
  </div>

  <div class="section-label">⭐ $renew_title</div>
  <div class="card">
    <div class="muted">$renew_hint</div>
    <div class="buy-grid">
      $renew_buttons
    </div>
  </div>

  <div class="section-label">📶 Докупить трафик</div>
  <div class="card">
    <div class="muted">Пакеты действуют на текущую подписку, трафик суммируется.</div>
    <div class="buy-grid">
      $traffic_buttons
    </div>
  </div>

  <div class="section-label">🤝 Партнёрская программа</div>
  <div class="card">
    <div class="muted">Приглашайте друзей — получайте 25% с каждого их пополнения на баланс.</div>
    <div class="linkrow">
      <input class="field" id="ref" readonly value="$ref_link">
      <button class="act copy" data-target="ref">Копировать</button>
    </div>
    <div id="refqr"></div>
    <div class="ref-stats">
      <span class="pill">👥 Приглашено: $ref_count</span>
      <span class="pill">💰 Заработано: $ref_earned ₽</span>
    </div>
  </div>

  <div class="section-label">📋 История платежей</div>
  <div class="card">
    <div class="hist">
      $history_rows
    </div>
  </div>

  <div class="section-label">🛠 Поддержка</div>
  <div class="card">
    <div class="hist">
      $tickets_rows
    </div>
    <form method="post" action="/cabinet/ticket" style="margin-top:14px;">
      <input type="hidden" name="vpn_id" value="$vpn_id">
      <div class="linkrow">
        <input class="field" name="text" placeholder="Опишите проблему…" required>
        <button class="act" type="submit">Отправить</button>
      </div>
    </form>
    <div class="muted" style="margin-top:8px;">Ответ поддержки придёт вам в Telegram.</div>
  </div>

  <div class="foot">
    Поддержка: <a href="https://t.me/$bot_username">@$bot_username</a>
  </div>
</div>
$qr_script
</body>
</html>
""")

PAGE_PAY = Template("""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>SafeSurf — Оплата</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    background: #0a0f1a; color: #f1f5f9; min-height: 100vh;
    display: flex; align-items: center; justify-content: center;
    padding: 20px; font-family: -apple-system, 'Segoe UI', Roboto, Arial, sans-serif;
    overflow-x: hidden;
  }
  .aurora { position: fixed; inset: 0; z-index: -1; overflow: hidden; pointer-events: none; }
  .aurora i { position: absolute; border-radius: 50%; filter: blur(90px); opacity: .45;
    animation: drift 22s ease-in-out infinite alternate; }
  .aurora i:nth-child(1) { width: 55vw; height: 55vw; left: -18vw; top: -22vw;
    background: radial-gradient(circle, rgba(37,99,235,.55), transparent 65%); }
  .aurora i:nth-child(2) { width: 48vw; height: 48vw; right: -16vw; top: -10vw;
    background: radial-gradient(circle, rgba(124,58,237,.35), transparent 65%);
    animation-delay: -8s; }
  @keyframes drift { from { transform: translate(0,0) scale(1); } to { transform: translate(6vw,4vw) scale(1.12); } }
  @media (prefers-reduced-motion: reduce) { .aurora i { animation: none !important; } }
  .card {
    background: rgba(15,23,42,.72); border: 1px solid rgba(51,65,85,.4);
    border-radius: 20px; padding: 30px 26px; max-width: 420px; width: 100%;
    text-align: center; backdrop-filter: blur(16px); -webkit-backdrop-filter: blur(16px);
    box-shadow: 0 8px 32px rgba(0,0,0,.35);
  }
  .logo {
    font-size: 30px; font-weight: 800; letter-spacing: -.02em;
    background: linear-gradient(90deg, #60a5fa, #22c55e, #60a5fa);
    background-size: 200% auto;
    -webkit-background-clip: text; background-clip: text; color: transparent;
    animation: shine 6s linear infinite;
  }
  @keyframes shine { to { background-position: 200% center; } }
  p { color: #94a3b8; margin: 16px 0 24px; line-height: 1.6; font-size: 14.5px; }
  a.btn, button.act {
    display: block; width: 100%; border: none; cursor: pointer;
    background: linear-gradient(135deg, #2563eb, #3b82f6 55%, #60a5fa); color: #fff;
    font-weight: 700; text-decoration: none; padding: 15px; border-radius: 14px; font-size: 16px;
    box-shadow: 0 8px 24px rgba(37,99,235,.4);
    transition: transform .15s ease, filter .15s ease;
  }
  a.btn:hover, button.act:hover { transform: translateY(-1px); filter: brightness(1.1); }
  .muted { color: #64748b; font-size: 12px; margin-top: 16px; }
</style>
</head>
<body>
  <div class="aurora"><i></i><i></i></div>
  <div class="card">
    <div class="logo">SafeSurf</div>
    <p>$message</p>
    <a class="btn" href="$pay_url" target="_blank">Перейти к оплате</a>
    <div class="muted">После оплаты заказ выполнится автоматически в течение минуты.</div>
  </div>
</body>
</html>
""")

PAGE_TICKET = Template("""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>SafeSurf — Обращение #$ticket_id</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    background: #0a0f1a; color: #f1f5f9; min-height: 100vh;
    display: flex; justify-content: center;
    padding: 24px 14px 48px; font-family: -apple-system, 'Segoe UI', Roboto, Arial, sans-serif;
    overflow-x: hidden;
  }
  .aurora { position: fixed; inset: 0; z-index: -1; overflow: hidden; pointer-events: none; }
  .aurora i { position: absolute; border-radius: 50%; filter: blur(90px); opacity: .45;
    animation: drift 22s ease-in-out infinite alternate; }
  .aurora i:nth-child(1) { width: 55vw; height: 55vw; left: -18vw; top: -22vw;
    background: radial-gradient(circle, rgba(37,99,235,.55), transparent 65%); }
  .aurora i:nth-child(2) { width: 48vw; height: 48vw; right: -16vw; top: -10vw;
    background: radial-gradient(circle, rgba(124,58,237,.35), transparent 65%);
    animation-delay: -8s; }
  @keyframes drift { from { transform: translate(0,0) scale(1); } to { transform: translate(6vw,4vw) scale(1.12); } }
  @media (prefers-reduced-motion: reduce) { .aurora i { animation: none !important; } }
  .wrap { width: 100%; max-width: 460px; }
  .card {
    background: rgba(15,23,42,.72); border: 1px solid rgba(51,65,85,.4);
    border-radius: 20px; padding: 24px 22px; backdrop-filter: blur(16px);
    -webkit-backdrop-filter: blur(16px);
    box-shadow: 0 8px 32px rgba(0,0,0,.35);
  }
  h1 { font-size: 19px; letter-spacing: -.01em; margin-bottom: 16px; }
  .msg { margin-bottom: 14px; }
  .msg .who { font-size: 11px; font-weight: 700; letter-spacing: .12em; text-transform: uppercase; color: #60a5fa; margin-bottom: 4px; }
  .msg.user .who { color: #22c55e; }
  .msg .body { font-size: 14px; line-height: 1.55; white-space: pre-wrap; }
  .muted { color: #94a3b8; font-size: 13px; line-height: 1.5; }
  form { margin-top: 8px; }
  input.field {
    width: 100%; background: rgba(10,15,26,.85); border: 1px solid rgba(51,65,85,.6);
    color: #f1f5f9; border-radius: 14px; padding: 13px 14px; font-size: 14px; margin-bottom: 10px;
    transition: border-color .2s ease, box-shadow .2s ease;
  }
  input.field:focus { outline: none; border-color: rgba(96,165,250,.6);
    box-shadow: 0 0 0 3px rgba(59,130,246,.18); }
  button.act {
    width: 100%; border: none; border-radius: 14px; padding: 14px; cursor: pointer;
    font-size: 15px; font-weight: 700;
    background: linear-gradient(135deg, #2563eb, #3b82f6 55%, #60a5fa); color: #fff;
    box-shadow: 0 8px 24px rgba(37,99,235,.4);
    transition: transform .15s ease, filter .15s ease;
  }
  button.act:hover { transform: translateY(-1px); filter: brightness(1.1); }
  a.back { display: inline-block; color: #60a5fa; text-decoration: none; font-size: 13px; margin-top: 16px; }
</style>
</head>
<body>
<div class="aurora"><i></i><i></i></div>
<div class="wrap">
  <div class="card">
    <h1>🎫 Обращение #$ticket_id $status_icon</h1>
    $messages_html
    $reply_form
    <a class="back" href="$cabinet_url">← Назад в кабинет</a>
  </div>
</div>
</body>
</html>
""")

PAGE_NO_SUB = Template("""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>SafeSurf</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    background: #0a0f1a; color: #f1f5f9; min-height: 100vh;
    display: flex; align-items: center; justify-content: center;
    padding: 20px; font-family: -apple-system, 'Segoe UI', Roboto, Arial, sans-serif;
    overflow-x: hidden;
  }
  .aurora { position: fixed; inset: 0; z-index: -1; overflow: hidden; pointer-events: none; }
  .aurora i { position: absolute; border-radius: 50%; filter: blur(90px); opacity: .45;
    animation: drift 22s ease-in-out infinite alternate; }
  .aurora i:nth-child(1) { width: 55vw; height: 55vw; left: -18vw; top: -22vw;
    background: radial-gradient(circle, rgba(37,99,235,.55), transparent 65%); }
  .aurora i:nth-child(2) { width: 48vw; height: 48vw; right: -16vw; top: -10vw;
    background: radial-gradient(circle, rgba(124,58,237,.35), transparent 65%);
    animation-delay: -8s; }
  @keyframes drift { from { transform: translate(0,0) scale(1); } to { transform: translate(6vw,4vw) scale(1.12); } }
  @media (prefers-reduced-motion: reduce) { .aurora i { animation: none !important; } }
  .card {
    background: rgba(15,23,42,.72); border: 1px solid rgba(51,65,85,.4);
    border-radius: 20px; padding: 30px 26px; max-width: 420px; width: 100%;
    text-align: center; backdrop-filter: blur(16px); -webkit-backdrop-filter: blur(16px);
    box-shadow: 0 8px 32px rgba(0,0,0,.35);
  }
  .logo {
    font-size: 30px; font-weight: 800; letter-spacing: -.02em;
    background: linear-gradient(90deg, #60a5fa, #22c55e, #60a5fa);
    background-size: 200% auto;
    -webkit-background-clip: text; background-clip: text; color: transparent;
    animation: shine 6s linear infinite;
  }
  @keyframes shine { to { background-position: 200% center; } }
  p { color: #94a3b8; margin: 16px 0 24px; line-height: 1.6; font-size: 14.5px; }
  a.btn, button.act {
    display: block; width: 100%; border: none; cursor: pointer;
    background: linear-gradient(135deg, #2563eb, #3b82f6 55%, #60a5fa); color: #fff;
    font-weight: 700; text-decoration: none; padding: 15px; border-radius: 14px; font-size: 16px;
    box-shadow: 0 8px 24px rgba(37,99,235,.4);
    transition: transform .15s ease, filter .15s ease;
  }
  a.btn:hover, button.act:hover { transform: translateY(-1px); filter: brightness(1.1); }
  .muted { color: #64748b; font-size: 12px; margin-top: 16px; }
</style>
</head>
<body>
  <div class="aurora"><i></i><i></i></div>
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
    colorDark: "#0f172a", colorLight: "#ffffff",
  });
  new QRCode(document.getElementById("refqr"), {
    text: "$ref_link", width: 140, height: 140,
    colorDark: "#0f172a", colorLight: "#ffffff",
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
    Telegram.WebApp.setHeaderColor("#0a0f1a");
    Telegram.WebApp.setBackgroundColor("#0a0f1a");
  }
</script>
"""

APP_BOOTSTRAP = Template("""<!DOCTYPE html>
<html lang="ru">
<head><meta charset="utf-8"><title>SafeSurf</title></head>
<body style="background:#0a0f1a;color:#94a3b8;display:flex;min-height:100vh;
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

CARDLINK_SHOP_ID = ENV.get("CARDLINK_SHOP_ID", "")
CARDLINK_API_TOKEN = ENV.get("CARDLINK_API_TOKEN", "")
CARDLINK_BASE_URL = ENV.get("CARDLINK_BASE_URL", "https://cardlink.link/api/v1")
BOT_ADMINS = [
    int(admin_id.strip())
    for admin_id in ENV.get("BOT_ADMINS", "").split(",")
    if admin_id.strip().lstrip("-").isdigit()
]
# Aggregated team subscription: comma-separated upstream subscription URLs
# (master panel, second server). Served at GET /teamsub (merged, deduped).
TEAM_SUB_URLS = [u.strip() for u in ENV.get("TEAM_SUB_URLS", "").split(",") if u.strip()]
TEAM_SUB_CACHE: dict = {"at": 0.0, "body": ""}

SESSION: ClientSession | None = None
INBOUNDS_CACHE: dict[str, tuple[float, list[dict]]] = {}
BOT_USERNAME_RESOLVED_AT = 0.0
PLANS_CACHE: dict = {"mtime": 0.0, "data": {"durations": [], "plans": []}}
PACKAGES_CACHE: dict = {"mtime": 0.0, "packages": []}

GB = 1024**3


def subscription_url(vpn_id: str) -> str:
    base = PUBLIC_HOST.rstrip("/")
    return f"{base}:{SUBSCRIPTION_PORT}{SUBSCRIPTION_PATH}{vpn_id}"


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


def db_execute(sql: str, params: tuple = ()) -> None:
    connection = sqlite3.connect(DB_PATH)
    try:
        connection.execute(sql, params)
        connection.commit()
    finally:
        connection.close()


def find_user_by_vpn_id(vpn_id: str) -> tuple | None:
    rows = db_query(
        "SELECT tg_id, first_name, username, vpn_id FROM users WHERE vpn_id = ?", (vpn_id,)
    )
    return rows[0] if rows else None


def find_user_by_tg_id(tg_id: int) -> tuple | None:
    rows = db_query(
        "SELECT tg_id, first_name, username, vpn_id FROM users WHERE tg_id = ?", (tg_id,)
    )
    return rows[0] if rows else None


def get_balance_kopeks(tg_id: int) -> int:
    rows = db_query("SELECT kopeks FROM balances WHERE tg_id = ?", (tg_id,))
    return rows[0][0] if rows else 0


def get_referral_stats(tg_id: int) -> tuple[int, float]:
    invited = db_query(
        "SELECT COUNT(*) FROM referrals WHERE referrer_tg_id = ?", (tg_id,)
    )[0][0]
    earned = db_query(
        "SELECT COALESCE(SUM(amount), 0) FROM referrer_rewards "
        "WHERE user_tg_id = ? AND reward_type = 'money'",
        (tg_id,),
    )[0][0]
    return invited, float(earned or 0)


def get_payment_history(tg_id: int, limit: int = 10) -> list[tuple]:
    return db_query(
        "SELECT payment_id, subscription, status, created_at FROM transactions "
        "WHERE tg_id = ? ORDER BY created_at DESC LIMIT ?",
        (tg_id, limit),
    )


def get_tickets(tg_id: int) -> list[tuple]:
    return db_query(
        "SELECT id, subject, status, updated_at FROM tickets "
        "WHERE tg_id = ? ORDER BY updated_at DESC LIMIT 10",
        (tg_id,),
    )


def get_ticket(ticket_id: int, tg_id: int) -> tuple | None:
    rows = db_query("SELECT id, tg_id, status FROM tickets WHERE id = ?", (ticket_id,))
    if not rows or rows[0][1] != tg_id:
        return None
    return rows[0]


def get_ticket_messages(ticket_id: int) -> list[tuple]:
    return db_query(
        "SELECT sender, text, created_at FROM ticket_messages "
        "WHERE ticket_id = ? ORDER BY created_at ASC LIMIT 100",
        (ticket_id,),
    )


def ticket_create(tg_id: int, subject: str) -> int:
    connection = sqlite3.connect(DB_PATH)
    try:
        cursor = connection.execute(
            "INSERT INTO tickets (tg_id, subject, status, created_at, updated_at) "
            "VALUES (?, ?, 'open', datetime('now'), datetime('now'))",
            (tg_id, subject[:64]),
        )
        connection.commit()
        return int(cursor.lastrowid)
    finally:
        connection.close()


def ticket_add_message(ticket_id: int, sender: str, text: str, new_status: str) -> None:
    connection = sqlite3.connect(DB_PATH)
    try:
        connection.execute(
            "INSERT INTO ticket_messages (ticket_id, sender, text, created_at) "
            "VALUES (?, ?, ?, datetime('now'))",
            (ticket_id, sender, text),
        )
        connection.execute(
            "UPDATE tickets SET status = ?, updated_at = datetime('now') WHERE id = ?",
            (new_status, ticket_id),
        )
        connection.commit()
    finally:
        connection.close()


def load_plans() -> dict:
    path = DATA_DIR / "plans.json"
    try:
        mtime = path.stat().st_mtime
        if mtime != PLANS_CACHE["mtime"]:
            PLANS_CACHE["data"] = json.loads(path.read_text(encoding="utf-8"))
            PLANS_CACHE["mtime"] = mtime
    except Exception as exception:
        logger.error(f"Failed to load plans.json: {exception}")
    return PLANS_CACHE["data"]


def load_traffic_packages() -> list[dict]:
    path = DATA_DIR / "traffic_packages.json"
    try:
        mtime = path.stat().st_mtime
        if mtime != PACKAGES_CACHE["mtime"]:
            data = json.loads(path.read_text(encoding="utf-8"))
            PACKAGES_CACHE["packages"] = [
                p for p in data.get("packages", []) if p.get("enabled", True)
            ]
            PACKAGES_CACHE["mtime"] = mtime
    except Exception as exception:
        logger.error(f"Failed to load traffic_packages.json: {exception}")
    return PACKAGES_CACHE["packages"]


def plan_price_rub(devices: int, duration: int) -> float | None:
    for plan in load_plans().get("plans", []):
        if plan.get("devices") == devices:
            price = (plan.get("prices") or {}).get("RUB", {}).get(str(duration))
            return float(price) if price is not None else None
    return None


def panel_hosts() -> list[str]:
    rows = db_query("SELECT host FROM servers WHERE online = 1")
    if not rows:
        rows = db_query("SELECT host FROM servers")
    return [row[0] for row in rows]


async def panel_inbounds(host: str) -> list[dict]:
    cached = INBOUNDS_CACHE.get(host)
    if cached and time.time() - cached[0] < 30:
        return cached[1]
    session = await get_session()
    try:
        async with session.get(
            f"{host.rstrip('/')}/panel/api/inbounds/list",
            headers={"Authorization": f"Bearer {XUI_TOKEN}", "Accept": "application/json"},
        ) as response:
            body = await response.json()
            inbounds = body.get("obj") or []
            INBOUNDS_CACHE[host] = (time.time(), inbounds)
            return inbounds
    except Exception as exception:
        logger.error(f"Panel inbounds/list failed for {host}: {exception}")
        return cached[1] if cached else []


async def client_stats(tg_id: int) -> dict | None:
    """Aggregate panel data for a client: limits from inbound settings,
    activity/traffic from clientStats."""
    email = str(tg_id)
    merged: dict | None = None
    for host in panel_hosts():
        for inbound in await panel_inbounds(host):
            settings = inbound.get("settings") or {}
            if isinstance(settings, str):
                settings = json.loads(settings)
            for client in settings.get("clients", []):
                if client.get("email") == email:
                    merged = merged or {}
                    merged["limit"] = client.get("limitIp") or 0
                    merged["total"] = max(
                        merged.get("total", 0), int(client.get("totalGB") or 0)
                    )
            for stat in inbound.get("clientStats") or []:
                if stat.get("email") == email:
                    merged = merged or {}
                    merged["enable"] = bool(merged.get("enable") or stat.get("enable"))
                    seen = int(stat.get("lastOnline") or 0)
                    if seen > 0:
                        merged["devices_online"] = merged.get("devices_online", 0) + 1
                        merged["last_online"] = max(
                            merged.get("last_online", 0), seen
                        )
                    merged["up"] = merged.get("up", 0) + int(stat.get("up") or 0)
                    merged["down"] = merged.get("down", 0) + int(stat.get("down") or 0)
                    merged["expiry_time"] = max(
                        merged.get("expiry_time", 0), int(stat.get("expiryTime") or 0)
                    )
    return merged


async def create_cardlink_bill(amount_rub: float, title: str) -> tuple[str | None, str | None]:
    if not CARDLINK_SHOP_ID or not CARDLINK_API_TOKEN:
        logger.error("Cardlink credentials are not configured for the cabinet.")
        return None, None
    session = await get_session()
    payload = {
        "amount": f"{amount_rub:g}",
        "shop_id": CARDLINK_SHOP_ID,
        "order_id": str(uuid.uuid4()),
        "name": title,
        "description": title,
        "currency_in": "RUB",
        "ttl": 3600,
        "success_url": f"https://t.me/{BOT_USERNAME}",
        "fail_url": f"https://t.me/{BOT_USERNAME}",
    }
    try:
        async with session.post(
            f"{CARDLINK_BASE_URL}/bill/create",
            json=payload,
            headers={
                "Authorization": f"Bearer {CARDLINK_API_TOKEN}",
                "Accept": "application/json",
            },
        ) as response:
            body = await response.json()
            if response.status != 200 or not body.get("success"):
                logger.error(f"Cardlink bill creation failed: {response.status} {body}")
                return None, None
            return body.get("bill_id"), body.get("link_page_url") or body.get("link_url")
    except Exception as exception:
        logger.error(f"Cardlink bill creation error: {exception}")
        return None, None


async def notify_admins_ticket(text: str, ticket_id: int) -> None:
    """Send a ticket notification to all bot admins with reply/close inline
    buttons — the bot handles these callbacks when an admin clicks them."""
    if not BOT_TOKEN or not BOT_ADMINS:
        return
    session = await get_session()
    payload = {
        "text": text,
        "parse_mode": "HTML",
        "reply_markup": {
            "inline_keyboard": [
                [
                    {"text": "✍️ Ответить", "callback_data": f"tickets:areply:{ticket_id}"},
                    {"text": "✅ Закрыть", "callback_data": f"tickets:close:{ticket_id}"},
                ]
            ]
        },
    }
    for admin_id in BOT_ADMINS:
        try:
            async with session.post(
                f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                json={"chat_id": admin_id, **payload},
            ) as response:
                if response.status != 200:
                    logger.warning(f"Ticket notify to {admin_id} failed: {response.status}")
        except Exception as exception:
            logger.warning(f"Ticket notify to {admin_id} error: {exception}")


async def notify_user_message(chat_id: int, text: str) -> None:
    if not BOT_TOKEN:
        return
    session = await get_session()
    try:
        async with session.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
            json={"chat_id": chat_id, "text": text, "parse_mode": "HTML"},
        ) as response:
            if response.status != 200:
                logger.warning(f"User notify to {chat_id} failed: {response.status}")
    except Exception as exception:
        logger.warning(f"User notify error: {exception}")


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


def fmt_gb(num_bytes: float) -> str:
    if num_bytes <= 0:
        return "0 ГБ"
    return f"{num_bytes / GB:.1f} ГБ"


def fmt_days(expiry_ms: int) -> tuple[str, str]:
    if expiry_ms <= 0:
        return "бессрочно", "∞"
    now_ms = int(time.time() * 1000)
    days = max(0, (expiry_ms - now_ms) // 86400000)
    date = time.strftime("%d.%m.%Y", time.localtime(expiry_ms / 1000))
    return f"{date} · {days} дн", str(days)


def fmt_activity(last_online: int) -> str:
    if last_online <= 0:
        return "нет подключений"
    delta = int(time.time() * 1000) - last_online
    if delta < 5 * 60_000:
        return "онлайн"
    minutes = delta // 60_000
    if minutes < 60:
        return f"{minutes} мин назад"
    hours = minutes // 60
    if hours < 24:
        return f"{hours} ч назад"
    return f"{hours // 24} дн назад"


def pack_subscription(
    state: str, is_extend: bool, tg_id: int, devices: int, duration: int, price: float
) -> str:
    return (
        f"subscription:{state}:{1 if is_extend else 0}:0:"
        f"{tg_id}:{devices}:{duration}:{price}"
    )


def buy_button(vpn_id: str, kind: str, item: int, label: str, price: float) -> str:
    return (
        f'<form method="post" action="/cabinet/buy">'
        f'<input type="hidden" name="vpn_id" value="{vpn_id}">'
        f'<input type="hidden" name="kind" value="{kind}">'
        f'<input type="hidden" name="item" value="{item}">'
        f'<button class="buy" type="submit">{label}'
        f'<span class="price">{price:g} ₽</span></button></form>'
    )


def tickets_rows_html(tg_id: int, vpn_id: str) -> str:
    rows = get_tickets(tg_id)
    icons = {"open": "🟡", "answered": "🔵", "closed": "⚪️"}
    if not rows:
        return '<div class="muted">Обращений нет — напишите, если что-то не работает.</div>'
    lines = []
    for ticket_id, subject, status, _updated in rows:
        icon = icons.get(status, "•")
        text = (subject or f"Обращение #{ticket_id}")[:40]
        lines.append(
            f'<div class="row"><span>{icon} <a style="color:#93c5fd;text-decoration:none;" '
            f'href="/cabinet/ticket/{ticket_id}?vpn_id={vpn_id}">{text}</a></span>'
            f'<span class="when">#{ticket_id}</span></div>'
        )
    return "".join(lines)


def history_html(tg_id: int) -> str:
    rows = get_payment_history(tg_id)
    if not rows:
        return '<div class="muted">Платежей пока не было.</div>'
    icons = {"completed": "✅", "canceled": "❌", "refunded": "↩️"}
    lines = []
    for _payment_id, subscription, status, created_at in rows:
        parts = (subscription or "").split(":")
        state = parts[1] if len(parts) > 1 else ""
        duration = parts[6] if len(parts) > 6 else ""
        price = parts[7] if len(parts) > 7 else "—"
        try:
            when = time.strftime("%d.%m.%Y", time.strptime(created_at[:19], "%Y-%m-%d %H:%M:%S"))
        except Exception:
            when = str(created_at)[:10]
        if state == "traffic":
            product = f"Трафик +{duration} ГБ"
        elif state == "balance":
            product = f"Пополнение баланса"
        else:
            product = f"Подписка {duration} дн"
        icon = icons.get(status, "⏳")
        lines.append(
            f'<div class="row"><span>{icon} {product}</span>'
            f'<span class="when">{when}</span>'
            f'<span class="sum">{price} ₽</span></div>'
        )
    return "".join(lines)


def render_cabinet_html(
    tg_id: int,
    name: str,
    stats: dict | None,
    vpn_id: str,
    bot_username: str,
    webapp: bool,
) -> str:
    if not stats:
        return PAGE_NO_SUB.substitute(
            message="Активная подписка не найдена. Оформите её в боте — это займёт минуту.",
            bot_username=bot_username,
        )

    plans = load_plans()
    durations = plans.get("durations", [])
    devices = (plans.get("plans") or [{}])[0].get("devices", 5)
    packages = load_traffic_packages()

    now_ms = int(time.time() * 1000)
    expiry_ms = stats.get("expiry_time", 0)
    unlimited_traffic = stats.get("total", 0) <= 0
    active = stats.get("enable", True) and (expiry_ms <= 0 or expiry_ms > now_ms)

    used = stats.get("up", 0) + stats.get("down", 0)
    if unlimited_traffic:
        traffic_pct = 0
        zone_color = "#22c55e"
        zone_label = "Безлимитный трафик"
        traffic_big = "∞"
        traffic_sub = f"Использовано {fmt_gb(used)}"
    else:
        total = stats["total"]
        traffic_pct = max(1, min(100, int(used / total * 100)))
        if traffic_pct < 70:
            zone_color = "#22c55e"
        elif traffic_pct < 90:
            zone_color = "#FFB800"
        else:
            zone_color = "#FF3B5C"
        zone_label = "Трафик"
        traffic_big = f"{traffic_pct}<small>%</small>"
        traffic_sub = f"{fmt_gb(used)} из {fmt_gb(total)}"

    if not active:
        zone_color = "#FF3B5C"
        zone_label = "Подписка истекла"

    status = "Активна" if active else "Истекла"
    expiry_text, days_left = fmt_days(expiry_ms)
    limit = stats.get("limit", 0)
    devices_online = stats.get("devices_online", 0)
    devices_text = f"{devices_online} / {limit if limit > 0 else '∞'}"
    activity = fmt_activity(stats.get("last_online", 0))
    sub_link = subscription_url(vpn_id)

    balance = get_balance_kopeks(tg_id) / 100
    ref_count, ref_earned = get_referral_stats(tg_id)
    ref_link = f"https://t.me/{bot_username}?start={tg_id}"

    renew_title = "Продлить подписку" if active else "Восстановить подписку"
    renew_hint = (
        "Продление добавит дни к текущей дате окончания."
        if active
        else "Оплатите тариф, чтобы снова получить доступ."
    )
    renew_buttons = []
    for duration in durations:
        price = plan_price_rub(devices, duration)
        if price is None:
            continue
        renew_buttons.append(
            buy_button(vpn_id, "renew", duration, f"📅 {duration} дн", price)
        )

    traffic_buttons = []
    for package in packages:
        traffic_buttons.append(
            buy_button(
                vpn_id, "traffic", package["gb"], f"📶 +{package['gb']} ГБ", package["rub"]
            )
        )

    page = PAGE.substitute(
        zone_color=zone_color,
        zone_label=zone_label,
        status=status,
        traffic_big=traffic_big,
        traffic_sub=traffic_sub,
        traffic_pct=traffic_pct,
        expiry_text=expiry_text,
        devices_text=devices_text,
        activity=activity,
        days_left=days_left,
        total_used=fmt_gb(used),
        balance=f"{balance:g}",
        sub_link=sub_link,
        renew_title=renew_title,
        renew_hint=renew_hint,
        renew_buttons="".join(renew_buttons),
        traffic_buttons="".join(traffic_buttons),
        ref_link=ref_link,
        ref_count=ref_count,
        ref_earned=f"{ref_earned:g}",
        history_rows=history_html(tg_id),
        vpn_id=vpn_id,
        tickets_rows=tickets_rows_html(tg_id, vpn_id),
        bot_username=bot_username,
        qr_script=QR_SCRIPT.substitute(sub_link=sub_link, ref_link=ref_link),
    )
    if webapp:
        page = page.replace("</body>", WEBAPP_SCRIPT + "\n</body>")
    return page


async def handle_healthz(request: web.Request) -> web.Response:
    hosts = panel_hosts()
    clients = 0
    for host in hosts:
        for inbound in await panel_inbounds(host):
            clients += len(inbound.get("clientStats") or [])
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
    tg_id, first_name, _username, _vpn_id = user
    stats = await client_stats(tg_id)
    return web.Response(
        text=render_cabinet_html(tg_id, first_name, stats, vpn_id, bot_username, webapp=False),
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
        text=render_cabinet_html(tg_id, first_name, stats, vpn_id, bot_username, webapp=True),
        content_type="text/html",
    )


async def handle_buy(request: web.Request) -> web.Response:
    bot_username = await resolve_bot_username()
    try:
        form = await request.post()
        vpn_id = str(form.get("vpn_id", "")).strip()
        kind = str(form.get("kind", ""))
        item = int(form.get("item", "0"))
    except Exception:
        return web.Response(status=400, text="Bad request")

    user = find_user_by_vpn_id(vpn_id)
    if not user or item <= 0:
        return web.Response(
            text=PAGE_NO_SUB.substitute(
                message="Пользователь не найден. Откройте кабинет из профиля бота.",
                bot_username=bot_username,
            ),
            content_type="text/html",
        )
    tg_id, _first_name, _username, _vpn_id = user

    if kind == "renew":
        plans = load_plans()
        devices = (plans.get("plans") or [{}])[0].get("devices", 5)
        price = plan_price_rub(devices, item)
        if price is None:
            return web.Response(status=400, text="Unknown tariff")
        has_subscription = await client_stats(tg_id) is not None
        title = f"SafeSurf: {'продление' if has_subscription else 'подписка'} {item} дн"
        packed = pack_subscription(
            "pay_cardlink", is_extend=has_subscription, tg_id=tg_id,
            devices=devices, duration=item, price=price,
        )
    elif kind == "traffic":
        package = next((p for p in load_traffic_packages() if p["gb"] == item), None)
        if not package:
            return web.Response(status=400, text="Unknown package")
        price = float(package["rub"])
        title = f"SafeSurf: трафик +{item} ГБ"
        packed = pack_subscription(
            "traffic", is_extend=True, tg_id=tg_id, devices=0, duration=item, price=price
        )
    else:
        return web.Response(status=400, text="Unknown product")

    bill_id, pay_url = await create_cardlink_bill(price, title)
    if not bill_id or not pay_url:
        return web.Response(
            text=PAGE_NO_SUB.substitute(
                message="Не удалось создать счёт на оплату. Попробуйте позже или оплатите через бота.",
                bot_username=bot_username,
            ),
            content_type="text/html",
        )

    db_execute(
        "INSERT OR IGNORE INTO transactions "
        "(tg_id, payment_id, subscription, status, created_at, updated_at) "
        "VALUES (?, ?, ?, 'pending', datetime('now'), datetime('now'))",
        (tg_id, f"cardlink:{bill_id}", packed),
    )
    logger.info(f"[cabinet] Bill {bill_id} created for user {tg_id}: {kind} {item}")

    return web.Response(
        text=PAGE_PAY.substitute(
            message=f"Счёт на <b>{price:g} ₽</b> создан.<br>{title}.",
            pay_url=pay_url,
        ),
        content_type="text/html",
    )


async def handle_ticket_create(request: web.Request) -> web.Response:
    bot_username = await resolve_bot_username()
    try:
        form = await request.post()
        vpn_id = str(form.get("vpn_id", "")).strip()
        text = str(form.get("text", "")).strip()
    except Exception:
        return web.Response(status=400, text="Bad request")

    user = find_user_by_vpn_id(vpn_id)
    if not user or len(text) < 3:
        return web.Response(status=400, text="Bad request")
    tg_id, first_name, username, _vpn_id = user

    ticket_id = ticket_create(tg_id, text)
    ticket_add_message(ticket_id, "user", text[:4000], "open")

    shown_username = f"@{username}" if username else "—"
    await notify_admins_ticket(
        text=(
            f"🎫 <b>Новое обращение #{ticket_id} (кабинет)</b>\n\n"
            f"Пользователь: {shown_username} (<code>{tg_id}</code>)\n\n"
            f"<blockquote>{text[:500]}</blockquote>"
        ),
        ticket_id=ticket_id,
    )
    logger.info(f"[cabinet] Ticket {ticket_id} created by {tg_id}")

    cabinet_url = f"https://{request.host}/cabinet/u/{vpn_id}"
    return web.Response(
        text=PAGE_TICKET.substitute(
            ticket_id=ticket_id,
            status_icon="🟡",
            messages_html=_ticket_messages_html(get_ticket_messages(ticket_id)),
            reply_form=_ticket_reply_form(ticket_id, vpn_id, status="open"),
            cabinet_url=cabinet_url,
        ),
        content_type="text/html",
    )


async def handle_ticket_view(request: web.Request) -> web.Response:
    bot_username = await resolve_bot_username()
    ticket_id = int(request.match_info["ticket_id"])
    vpn_id = request.query.get("vpn_id", "").strip()

    user = find_user_by_vpn_id(vpn_id)
    ticket = get_ticket(ticket_id, user[0]) if user else None
    if not ticket:
        return web.Response(
            text=PAGE_NO_SUB.substitute(
                message="Обращение не найдено. Откройте кабинет из профиля бота.",
                bot_username=bot_username,
            ),
            content_type="text/html",
        )
    _id, _tg_id, status = ticket
    icons = {"open": "🟡", "answered": "🔵", "closed": "⚪️"}
    cabinet_url = f"https://{request.host}/cabinet/u/{vpn_id}"
    return web.Response(
        text=PAGE_TICKET.substitute(
            ticket_id=ticket_id,
            status_icon=icons.get(status, "•"),
            messages_html=_ticket_messages_html(get_ticket_messages(ticket_id)),
            reply_form=_ticket_reply_form(ticket_id, vpn_id, status),
            cabinet_url=cabinet_url,
        ),
        content_type="text/html",
    )


async def handle_ticket_reply(request: web.Request) -> web.Response:
    bot_username = await resolve_bot_username()
    ticket_id = int(request.match_info["ticket_id"])
    try:
        form = await request.post()
        vpn_id = str(form.get("vpn_id", "")).strip()
        text = str(form.get("text", "")).strip()
    except Exception:
        return web.Response(status=400, text="Bad request")

    user = find_user_by_vpn_id(vpn_id)
    ticket = get_ticket(ticket_id, user[0]) if user else None
    if not ticket or len(text) < 1:
        return web.Response(status=400, text="Bad request")
    tg_id, _first_name, username, _vpn_id = user
    _id, _owner, status = ticket
    if status == "closed":
        raise web.HTTPFound(f"/cabinet/ticket/{ticket_id}?vpn_id={vpn_id}")

    ticket_add_message(ticket_id, "user", text[:4000], "open")
    shown_username = f"@{username}" if username else "—"
    await notify_admins_ticket(
        text=(
            f"💬 <b>Ответ в обращении #{ticket_id} (кабинет)</b>\n\n"
            f"Пользователь: {shown_username} (<code>{tg_id}</code>)\n\n"
            f"<blockquote>{text[:500]}</blockquote>"
        ),
        ticket_id=ticket_id,
    )
    raise web.HTTPFound(f"/cabinet/ticket/{ticket_id}?vpn_id={vpn_id}")


def _ticket_messages_html(messages: list[tuple]) -> str:
    blocks = []
    for sender, text, created_at in messages:
        who = "Вы" if sender == "user" else "Поддержка"
        css = "msg user" if sender == "user" else "msg"
        safe_text = (
            text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        )
        blocks.append(
            f'<div class="{css}"><div class="who">{who}</div>'
            f'<div class="body">{safe_text}</div></div>'
        )
    return "".join(blocks) or '<div class="muted">Сообщений нет.</div>'


def _ticket_reply_form(ticket_id: int, vpn_id: str, status: str) -> str:
    if status == "closed":
        return '<div class="muted">Обращение закрыто.</div>'
    return (
        f'<form method="post" action="/cabinet/ticket/{ticket_id}/reply">'
        f'<input type="hidden" name="vpn_id" value="{vpn_id}">'
        f'<input class="field" name="text" placeholder="Ваш ответ…" required>'
        f'<button class="act" type="submit">Отправить</button></form>'
    )


async def handle_teamsub(request: web.Request) -> web.Response:
    """Aggregated team subscription: fetches all upstream sub URLs, merges
    their config lines (dedup), returns a single base64 subscription body."""
    if not TEAM_SUB_URLS:
        return web.Response(status=404, text="not configured")
    if time.time() - TEAM_SUB_CACHE["at"] < 60 and TEAM_SUB_CACHE["body"]:
        return web.Response(
            text=TEAM_SUB_CACHE["body"],
            content_type="text/plain",
            charset="utf-8",
            headers={"Content-Disposition": 'attachment; filename="team"'},
        )
    session = await get_session()
    lines: list[str] = []
    errors: list[str] = []
    for url in TEAM_SUB_URLS:
        try:
            async with session.get(url, timeout=ClientTimeout(total=12)) as response:
                raw = (await response.text()).strip()
            try:
                import base64

                decoded = base64.b64decode(raw).decode("utf-8", "replace")
            except Exception:
                decoded = raw
            for line in decoded.splitlines():
                line = line.strip()
                if line and line not in lines:
                    lines.append(line)
        except Exception as exception:
            logger.error(f"team-sub upstream failed {url}: {exception}")
            errors.append(url)
    if not lines:
        return web.Response(status=502, text="all upstreams failed")
    import base64

    body = base64.b64encode("\n".join(lines).encode()).decode()
    TEAM_SUB_CACHE["at"] = time.time()
    TEAM_SUB_CACHE["body"] = body
    logger.info(
        f"[teamsub] merged {len(lines)} configs from {len(TEAM_SUB_URLS) - len(errors)}/{len(TEAM_SUB_URLS)} upstreams"
    )
    return web.Response(
        text=body,
        content_type="text/plain",
        charset="utf-8",
        headers={"Content-Disposition": 'attachment; filename="team"'},
    )


S2_RELAY_SUB_URL = ENV.get(
    "S2_RELAY_SUB_URL",
    "https://83.147.232.128/315qi99z98o3qjfn/3e7inuxvjcl4gxq1",
)
S2_RELAY_CACHE: dict = {"at": 0.0, "body": ""}
_S2_IP = "83.147.232.128"
_RELAY_HOST = "157.228.152.16"


async def handle_s2sub(request: web.Request) -> web.Response:
    """S2 subscription rewritten to go through the S1 relay.

    reality/xhttp/hysteria2 -> S1:15443 (stream passthrough), ss -> S1:18388,
    ws/vmess/grpc -> S1:443 (nginx http locations proxy to S2:443)."""
    if not S2_RELAY_SUB_URL:
        return web.Response(status=404, text="not configured")
    if time.time() - S2_RELAY_CACHE["at"] < 60 and S2_RELAY_CACHE["body"]:
        return web.Response(
            text=S2_RELAY_CACHE["body"],
            content_type="text/plain",
            charset="utf-8",
            headers={"Content-Disposition": 'attachment; filename="s2-team"'},
        )
    import base64
    import json

    session = await get_session()
    try:
        async with session.get(S2_RELAY_SUB_URL, timeout=ClientTimeout(total=12)) as response:
            raw = (await response.text()).strip()
    except Exception as exception:
        logger.error(f"s2sub upstream failed: {exception}")
        return web.Response(status=502, text="upstream failed")
    try:
        decoded = base64.b64decode(raw).decode("utf-8", "replace")
    except Exception:
        decoded = raw
    rewritten: list[str] = []
    for line in decoded.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("vmess://"):
            try:
                payload = json.loads(base64.b64decode(line[len("vmess://"):]).decode())
                if payload.get("add") == _S2_IP:
                    payload["add"] = _RELAY_HOST
                line = "vmess://" + base64.b64encode(
                    json.dumps(payload).encode()
                ).decode()
            except Exception:
                pass
        elif line.startswith("ss://"):
            line = line.replace(f"{_S2_IP}:8388", f"{_RELAY_HOST}:18388")
        elif line.startswith("tuic://"):
            line = line.replace(f"{_S2_IP}:8444", f"{_RELAY_HOST}:18444")
            if "sni=" not in line:
                main_part, frag = (line.split("#", 1) + [""])[:2] if "#" in line else (line, "")
                sep = "&" if "?" in main_part else "?"
                main_part = f"{main_part}{sep}sni={_S2_IP}"
                line = f"{main_part}#{frag}" if frag else main_part
        elif (
            line.startswith("hysteria2://")
            or "security=reality" in line
            or "type=xhttp" in line
        ):
            line = line.replace(f"{_S2_IP}:443", f"{_RELAY_HOST}:15443")
        else:
            line = line.replace(f"{_S2_IP}:443", f"{_RELAY_HOST}:443")
        rewritten.append(line)
    body = base64.b64encode("\n".join(rewritten).encode()).decode()
    S2_RELAY_CACHE["at"] = time.time()
    S2_RELAY_CACHE["body"] = body
    logger.info(f"[s2sub] relayed {len(rewritten)} configs")
    return web.Response(
        text=body,
        content_type="text/plain",
        charset="utf-8",
        headers={"Content-Disposition": 'attachment; filename="s2-team"'},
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
    app.router.add_post("/buy", handle_buy)
    app.router.add_post("/ticket", handle_ticket_create)
    app.router.add_get("/teamsub", handle_teamsub)
    app.router.add_get("/s2sub", handle_s2sub)
    app.router.add_get("/ticket/{ticket_id}", handle_ticket_view)
    app.router.add_post("/ticket/{ticket_id}/reply", handle_ticket_reply)

    port = int(os.environ.get("CABINET_PORT", "8090"))
    logger.info(f"SafeSurf cabinet starting on 127.0.0.1:{port} (db: {DB_PATH})")
    web.run_app(app, host="127.0.0.1", port=port, print=None)


if __name__ == "__main__":
    main()
