#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import os
import json
import time
import threading
import requests
from datetime import datetime, timezone

DB_BASE = "https://yalla-life-default-rtdb.firebaseio.com"
PERSONAL_API_URL = "https://play.sweetngd.com/Webservers/Game/GameUserPersonal"
BET_RESULT_API_URL = "https://play.sweetngd.com/Webservers/Game/GameUserBetResult"
GAME_PAGE = "https://play.sweetngd.com/games/yallaFruitGame4/index.html"
APP_QUERY = "t=1796525963885&p=2&v=31000&region=1&statusHeight=130"

POLL_INTERVAL = 0.45
MAX_RUNTIME_SEC = int(os.environ.get("MAX_RUNTIME_SEC", "290"))

FRUITS = {
    1: {"id": 1, "name": "برتقال", "group": "SMALL", "multiplier": "5x",  "emoji": "🍊"},
    2: {"id": 2, "name": "ليمون",  "group": "SMALL", "multiplier": "5x",  "emoji": "🍋"},
    3: {"id": 3, "name": "عنب",    "group": "SMALL", "multiplier": "5x",  "emoji": "🍇"},
    4: {"id": 4, "name": "كرز",    "group": "BIG",   "multiplier": "45x", "emoji": "🍒"},
    5: {"id": 5, "name": "تفاح",   "group": "SMALL", "multiplier": "5x",  "emoji": "🍎"},
    6: {"id": 6, "name": "بطيخ",   "group": "BIG",   "multiplier": "25x", "emoji": "🍉"},
    7: {"id": 7, "name": "مانجو",  "group": "BIG",   "multiplier": "15x", "emoji": "🥭"},
    8: {"id": 8, "name": "فراولة", "group": "BIG",   "multiplier": "10x", "emoji": "🍓"},
}

DB_SECRET = os.environ.get("FIREBASE_SECRET", "").strip()
if not DB_SECRET:
    raise SystemExit("FIREBASE_SECRET is missing in GitHub Secrets.")

api_sess = requests.Session()
fb_sess = requests.Session()

active_label = ""
active_uid = ""
active_token = ""
tokens_pool = []
control_flags = {"paused": False, "banner_msg": "", "force_reset_ts": 0}

history = []
recorded_rounds = set()
logs = []
active_round_no = 0
bureau_ident = ""
server_rem_sec = 30
is_open_draw = False
rank_data = []
private_account = {"balance": 0, "dayWinSum": 0, "currentBets": [], "rankData": []}

def add_log(tag: str, msg: str) -> None:
    line = f"[{datetime.now().strftime('%H:%M:%S')}] [{tag}] {msg}"
    logs.append(line)
    if len(logs) > 30:
        logs.pop(0)
    print(line, flush=True)

def fb_url(path: str) -> str:
    return f"{DB_BASE}/{path}.json?auth={requests.utils.quote(DB_SECRET)}"

def api_headers() -> dict:
    return {
        "X-Requested-With": "com.weieyu.yalla",
        "User-Agent": (
            "Mozilla/5.0 (Linux; Android 16; 2412DPC0AG Build/BP2A.250605.031.A3; wv) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/158.0.8127.92 Mobile Safari/537.36"
        ),
        "Accept": "application/json, text/plain, */*",
        "Referer": f"{GAME_PAGE}?{APP_QUERY}&userid={active_uid}&token={active_token}",
    }

def safe_int(val, default=0) -> int:
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return default

def bootstrap_vault() -> None:
    try:
        r = fb_sess.get(fb_url("nexus_vault"), timeout=4.0).json()
        if not isinstance(r, dict):
            init_data = {
                "active": {"name": "", "userid": "", "token": ""},
                "tokens_pool": [],
                "control": control_flags
            }
            fb_sess.put(fb_url("nexus_vault"), json=init_data, timeout=4.0)
            add_log("VAULT", "Initialized secure nexus_vault.")
        else:
            sync_vault(r)
    except Exception as exc:
        add_log("ERR", f"Vault init error: {str(exc)[:50]}")

def sync_vault(cached: dict = None) -> None:
    global active_label, active_uid, active_token, tokens_pool, control_flags
    try:
        v = cached if isinstance(cached, dict) else fb_sess.get(fb_url("nexus_vault"), timeout=3.0).json()
        if not isinstance(v, dict):
            return
        act = v.get("active") or {}
        new_tok = str(act.get("token", "")).strip()
        new_uid = str(act.get("userid", "")).strip()
        new_lbl = str(act.get("name", "حساب نشط")).strip()

        if new_tok != active_token or new_uid != active_uid:
            active_token = new_tok
            active_uid = new_uid
            active_label = new_lbl or "حساب نشط"
            if active_token:
                add_log("AUTH", f"Loaded active token ({active_label})")

        if isinstance(v.get("tokens_pool"), list):
            tokens_pool = v["tokens_pool"]

        ctrl = v.get("control") or {}
        if isinstance(ctrl, dict):
            control_flags["paused"] = bool(ctrl.get("paused", False))
            control_flags["banner_msg"] = str(ctrl.get("banner_msg", ""))
            control_flags["force_reset_ts"] = safe_int(ctrl.get("force_reset_ts", 0), 0)
    except Exception:
        pass

def rotate_backup_token() -> bool:
    global active_label, active_uid, active_token
    for item in tokens_pool:
        cand_tok = str(item.get("token", "")).strip()
        cand_uid = str(item.get("userid", "")).strip()
        if cand_tok and cand_tok != active_token:
            active_token = cand_tok
            if cand_uid:
                active_uid = cand_uid
            active_label = str(item.get("name", "حساب احتياطي"))
            add_log("FAILOVER", f"Switched to backup token: {active_label}")
            try:
                fb_sess.put(
                    fb_url("nexus_vault/active"),
                    json={"name": active_label, "userid": active_uid, "token": active_token},
                    timeout=3.0
                )
            except Exception:
                pass
            return True
    return False

def fetch_winners_bg(b_no: int, ident: str) -> None:
    global rank_data
    try:
        r = api_sess.get(
            BET_RESULT_API_URL,
            params={"bureauno": str(b_no), "bureaunoident": ident, "userid": active_uid, "token": active_token},
            headers=api_headers(),
            timeout=3.0
        ).json()
        if str(r.get("code", "")) == "1000" and isinstance(r.get("data"), dict):
            raw_ranks = r["data"].get("rankData") or []
            out = []
            for idx, item in enumerate(raw_ranks[:3]):
                if isinstance(item, dict):
                    out.append({
                        "rank": idx + 1,
                        "name": str(item.get("nickname", "لاعب"))[:32],
                        "amount": item.get("getcoin", item.get("winSum", 0))
                    })
            rank_data = out
    except Exception:
        pass

def push_streams_bg(pub: dict, priv: dict) -> None:
    try:
        fb_sess.put(fb_url("fawakih_live"), json=pub, timeout=2.5)
        fb_sess.put(fb_url("nexus_vault/telemetry"), json=priv, timeout=2.5)
    except Exception:
        pass

def broadcast(status: str, ping_ms: int = 0, err: str = "") -> None:
    is_online = (status == "ONLINE") and (not control_flags["paused"])
    effective_status = "PAUSED" if control_flags["paused"] else status

    public_payload = {
        "connected": is_online,
        "status": effective_status,
        "banner_msg": control_flags["banner_msg"],
        "force_reset_ts": control_flags["force_reset_ts"],
        "ping_ms": ping_ms,
        "updatedAt": datetime.now(timezone.utc).isoformat(),
        "updatedTime": datetime.now().strftime("%H:%M:%S"),
        "currentNo": active_round_no,
        "startSecondNum": server_rem_sec,
        "isopenDraw": is_open_draw,
        "FruitItem": history[-40:],
        "previousFruits": history[-5:],
        "rankData": rank_data,
    }

    private_payload = {
        "status": effective_status,
        "error": err,
        "activeAccountName": active_label or "بانتظار التوكن",
        "activeUid": active_uid or "—",
        "account": {
            "balance": private_account.get("balance", 0),
            "dayWinSum": private_account.get("dayWinSum", 0),
            "currentBets": private_account.get("currentBets", []),
            "rankData": rank_data
        },
        "logs": logs[-20:],
        "updatedTime": datetime.now().strftime("%H:%M:%S")
    }
    threading.Thread(target=push_streams_bg, args=(public_payload, private_payload), daemon=True).start()

def poll_once(initial: bool = False) -> None:
    global active_round_no, bureau_ident, server_rem_sec, is_open_draw, private_account

    if control_flags["paused"]:
        broadcast("PAUSED", ping_ms=0)
        return

    if not active_token or not active_uid:
        if initial:
            add_log("WAIT", "بانتظار إضافة التوكن من لوحة التحكم admin.html")
        broadcast("WAITING_TOKEN", ping_ms=0, err="أضف USER_ID و TOKEN من لوحة التحكم.")
        return

    t0 = time.monotonic()
    resp = api_sess.get(
        PERSONAL_API_URL,
        params={"userid": active_uid, "token": active_token},
        headers=api_headers(),
        timeout=4.0
    )
    ping_ms = int((time.monotonic() - t0) * 1000)
    body = resp.json()
    code = str(body.get("code", ""))

    if code != "1000":
        msg = str(body.get("message", f"Code {code}"))
        add_log("ALERT", f"Session rejected ({code}): {msg}")
        if not rotate_backup_token():
            broadcast("TOKEN_EXPIRED", ping_ms=ping_ms, err=f"انتهت صلاحية التوكن ({msg})")
        return

    data = body.get("data") or {}
    if data.get("currentNo"):
        active_round_no = safe_int(data["currentNo"], active_round_no)
    if data.get("bureauNoIdent"):
        bureau_ident = str(data["bureauNoIdent"])
    if data.get("startSecondNum") is not None:
        server_rem_sec = max(0, safe_int(data["startSecondNum"], 0))

    raw_draw = data.get("isopenDraw") if "isopenDraw" in data else data.get("isOpenDraw", False)
    is_open_draw = bool(raw_draw)

    bets_clean = []
    for b in (data.get("currentBets") or []):
        if isinstance(b, dict):
            fid = safe_int(b.get("fruitId", 0), 0)
            coin = b.get("betCoin") or b.get("coin") or b.get("amount") or 0
            fname = FRUITS[fid]["name"] if fid in FRUITS else f"#{fid}"
            bets_clean.append({"fruitId": fid, "name": fname, "coin": coin})

    private_account = {
        "balance": data.get("balance", 0),
        "dayWinSum": data.get("dayWinSum", 0),
        "currentBets": bets_clean,
    }

    items = data.get("FruitItem") or []
    items_sorted = sorted(items, key=lambda x: safe_int(x.get("bureauNo", 0), 0))
    newest_id = None

    for item in items_sorted:
        b_no = safe_int(item.get("bureauNo", 0), 0)
        fid = safe_int(item.get("fruitId", 0), 0)
        if not b_no or fid not in FRUITS or b_no in recorded_rounds:
            continue
        recorded_rounds.add(b_no)
        f = FRUITS[fid]
        history.append({
            "bureauNo": b_no,
            "fruitId": fid,
            "name": f["name"],
            "emoji": f["emoji"],
            "group": f["group"],
            "multiplier": f["multiplier"],
            "time": datetime.now().strftime("%H:%M:%S")
        })
        history.sort(key=lambda x: x["bureauNo"])
        newest_id = b_no
        if not initial:
            add_log("ROUND", f"#{b_no} -> {f['emoji']} {f['name']} ({f['multiplier']})")

    if newest_id:
        date_prefix = bureau_ident[:8] if len(bureau_ident) >= 8 else datetime.now().strftime("%Y%m%d")
        ident = f"{date_prefix}{newest_id}"
        threading.Thread(target=fetch_winners_bg, args=(newest_id, ident), daemon=True).start()

    if initial:
        add_log("ONLINE", f"Connected | Round #{active_round_no} | Timer {server_rem_sec}s")

    broadcast("ONLINE", ping_ms=ping_ms)

def main() -> None:
    bootstrap_vault()
    poll_once(initial=True)
    start_time = time.monotonic()
    tick = 0

    while (time.monotonic() - start_time) < MAX_RUNTIME_SEC:
        loop_t0 = time.monotonic()
        try:
            if tick % 5 == 0:
                sync_vault()
            poll_once(initial=False)
            tick += 1
        except Exception as exc:
            add_log("NET", f"Retry: {str(exc)[:40]}")
        elapsed = time.monotonic() - loop_t0
        time.sleep(max(0.05, POLL_INTERVAL - elapsed))

    add_log("CYCLE", "Cycle complete; handing off to next run.")

if __name__ == "__main__":
    main()
      
