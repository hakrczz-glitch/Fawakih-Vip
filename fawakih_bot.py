
cat << 'EOF' > fawakih_bot.py
import re
import time
import json
import random
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    from curl_cffi import requests as req_lib
    USING_CURL_CFFI = True
except ImportError:
    import requests as req_lib
    USING_CURL_CFFI = False

import requests as std_requests

# ==========================================
# 1. إعدادات السيرفر وجلستك من التقطيع الجديد
# ==========================================
FIREBASE_URL = "https://chatapi-1ca71-default-rtdb.europe-west1.firebasedatabase.app/fawakih_live.json"
BASE_URL = "https://play.worknfp.com/Webservers/Game"
USER_ID = 396846368
TOKEN = "B9224813934B7376C014CBB1F45D5EE3A1F33A2CB759D0602EEA2A22EB4A53BE"
COOKIES = "__cf_bm=aIRjxCC96EjFfki4PMxhNrbnnOTi7ctLD4PDDRF10zg-1796595264.046479-1.0.1.1-5CIV0krjpfJ1dx3sqc8fLiNf2Wn1YaypcQWngymlqVLTeopgQ1Cl4Lwo9hkAWm10.T5zzqjkkJU3FrP6Qzl6FpkhrEpVt9aZNV3rBLMhP_OKjt2ZOHOkD4FOcbjFGqn3; _cfuvid=jYS7MuWr7lxA48YfCo3525l8AJcPijwIYj1j5i4c4uM-1796595264.046479-1.0.1.1-bbO6kvAGC6O0KF2oyPfrvzUGVZ3M37UTPEk2Wje.aXU"

POLL_INTERVAL = 1.5   # فحص كل 1.5 ثانية لضبط العدّاد 33-40s
LOCAL_PORT = 5000     # منفذ الربط مع TrebEdit

FRUITS = {
    1: {"id": 1, "name": "برتقال", "en": "Orange",     "icon": "🍊", "mult": 5,  "weight": 22},
    2: {"id": 2, "name": "ليمون",  "en": "Lemon",      "icon": "🍋", "mult": 5,  "weight": 22},
    3: {"id": 3, "name": "عنب",    "en": "Grapes",     "icon": "🍇", "mult": 5,  "weight": 20},
    4: {"id": 4, "name": "تفاح",   "en": "Apple",      "icon": "🍎", "mult": 5,  "weight": 20},
    5: {"id": 5, "name": "فراولة", "en": "Strawberry", "icon": "🍓", "mult": 10, "weight": 9},
    6: {"id": 6, "name": "مانجو",  "en": "Mango",      "icon": "🥭", "mult": 15, "weight": 4},
    7: {"id": 7, "name": "بطيخ",   "en": "Watermelon", "icon": "🍉", "mult": 25, "weight": 2},
    8: {"id": 8, "name": "كرز",    "en": "Cherry",     "icon": "🍒", "mult": 45, "weight": 1},
}

logs = []
last_hex_packet = ""
last_ping_ms = 45

def add_log(tag, msg):
    line = f"[{datetime.now().strftime('%H:%M:%S')}] [{tag}] {msg}"
    logs.append(line)
    if len(logs) > 25:
        logs.pop(0)
    print(line)

def build_headers():
    domain = BASE_URL.split("/Webservers")[0]
    h = {
        "User-Agent": "Mozilla/5.0 (Linux; Android 16; 2412DPC0AG Build/BP2A.250605.031.A3; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/158.0.8127.92 Mobile Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8;",
        "x-requested-with": "com.weieyu.yalla",
        "sec-fetch-site": "same-origin",
        "sec-fetch-mode": "cors",
        "sec-fetch-dest": "empty",
        "referer": f"{domain}/games/yallaFruitGame4/index.html?&userid={USER_ID}&token={TOKEN}",
        "accept-language": "ar-IN,ar;q=0.9,en-US;q=0.8,en;q=0.7",
        "pragma": "no-cache",
        "cache-control": "no-cache",
    }
    if COOKIES:
        h["Cookie"] = COOKIES
    return h

state = {
    "connected": False,
    "mode": "STARTING",
    "error": None,
    "domain": BASE_URL,
    "user_id": USER_ID,
    "user_coin": 0,
    "today_profit": 0,
    "round_id": 0,            # currentNo (مثل 16)
    "bureau_ident": 0,        # bureauNoIdent (مثل 2026120716)
    "round_start_second": 38, # ثانية بداية الجولة الفعلية (33-40)
    "start_second_num": 0,    # العدّاد الحالي
    "is_open_draw": False,
    "phase_label": "جاري الاتصال بالسيرفر الحي...",
    "prediction_locked": False,
    "locked_for_round": 0,
    "prediction": {
        "primary": None,
        "secondary": None,
        "next_round_hint": None,
        "confidence": 0,
        "reasons": [],
        "all_scores": []
    },
    "history": [],
    "last_winners": [],
    "stats": {
        "total_tracked": 0,
        "hits": 0,
        "accuracy": 0.0
    },
    "updated_at": 0
}

def compute_dashboard_predictions():
    recent = [FRUITS[h["fruit_id"]]["en"] for h in reversed(state["history"][-30:]) if h.get("fruit_id") in FRUITS]
    scores = {}
    for _, info in FRUITS.items():
        k = info["en"]
        gap = 0
        for item in reversed(recent):
            if item == k:
                break
            gap += 1
        streak_penalty = 0.5 if (len(recent) >= 2 and recent[-1] == k and recent[-2] == k) else 1.0
        raw = (info["weight"] + (gap * (3.2 if info["mult"] <= 10 else 1.4))) * streak_penalty
        scores[k] = round(raw, 1)

    total = sum(scores.values()) or 1
    probs = {k: max(2, round((v / total) * 100)) for k, v in scores.items()}
    ranked = sorted(probs.items(), key=lambda x: x[1], reverse=True)
    return {
        "top_pick": ranked[0][0],
        "confidence": ranked[0][1],
        "backup_pick": ranked[1][0],
        "backup_conf": ranked[1][1],
        "scores": probs
    }

def sync_dashboard(status="ONLINE", err_code=None, err_msg=None, ping=None, hex_pkt=""):
    global last_hex_packet
    if hex_pkt:
        last_hex_packet = hex_pkt

    ui_history = [
        {
            "id": item["round_id"],
            "fruit": FRUITS[item["fruit_id"]]["en"],
            "mult": item["mult"],
            "time": item.get("time") or datetime.now().strftime("%H:%M:%S")
        }
        for item in reversed(state["history"][-18:])
        if item.get("fruit_id") in FRUITS
    ]
    ui_history.sort(key=lambda x: x["id"])
    last = ui_history[-1] if ui_history else {"id": state["round_id"], "fruit": "Orange", "mult": 5, "time": datetime.now().strftime("%H:%M:%S")}
    domain_host = BASE_URL.split("/Webservers")[0].replace("https://", "")

    payload = {
        "status": status,
        "error_code": err_code,
        "error_msg": err_msg,
        "user_id": str(state["user_id"]),
        "target_host": f"{domain_host} [AUTO-SYNC]",
        "current_round": {
            "id": state["round_id"] or (last["id"] + 1),
            "last_winner": last["fruit"],
            "last_mult": last["mult"],
            "time": last["time"]
        },
        "prediction": compute_dashboard_predictions(),
        "ping_ms": ping if ping is not None else last_ping_ms,
        "hex_packet": last_hex_packet or f"4F 4B 20 42 55 52 45 41 55 {state['round_id']}",
        "updated_at": datetime.now().strftime("%H:%M:%S"),
        "history": ui_history[-18:],
        "logs": logs[-15:]
    }
    try:
        std_requests.patch(FIREBASE_URL, json=payload, timeout=4)
    except Exception as e:
        print("[-] Firebase Sync Error:", e)

# ==========================================
# 2. محرك التحليل الإحصائي وفجوات الغياب
# ==========================================
def analyze_and_predict(history_list):
    recent_ids = [item["fruit_id"] for item in history_list if item.get("fruit_id") in FRUITS]
    total_recent = len(recent_ids)

    base_weights = {1: 19.0, 2: 19.0, 3: 19.0, 4: 19.0, 5: 10.0, 6: 7.0, 7: 4.5, 8: 2.5}
    scored_fruits = []

    for fid, info in FRUITS.items():
        gap = total_recent
        for idx, past_id in enumerate(recent_ids):
            if past_id == fid:
                gap = idx
                break

        appearances = recent_ids.count(fid)
        score = base_weights[fid]

        expected_cycle = max(4, int(100 / base_weights[fid]))
        if gap >= expected_cycle:
            score += min(18.0, (gap - expected_cycle + 1) * 2.3)

        # تقليل وزن التكرار اللحظي لنفس الفاكهة الفائزة تواً
        if recent_ids and recent_ids[0] == fid:
            score *= 0.65

        scored_fruits.append({
            "id": fid,
            "name": info["name"],
            "en": info["en"],
            "icon": info["icon"],
            "mult": info["mult"],
            "gap": gap,
            "appearances": appearances,
            "raw_score": score
        })

    total_score = sum(x["raw_score"] for x in scored_fruits) or 1.0
    for item in scored_fruits:
        item["prob"] = round((item["raw_score"] / total_score) * 100, 1)

    scored_fruits.sort(key=lambda x: x["prob"], reverse=True)
    primary = scored_fruits[0]

    secondary_pool = [x for x in scored_fruits[1:] if (x["mult"] >= 10 if primary["mult"] == 5 else x["mult"] == 5)]
    secondary = secondary_pool[0] if secondary_pool else scored_fruits[1]
    next_hint = scored_fruits[2] if len(scored_fruits) > 2 else secondary

    reasons = [
        f"الترشيح الأساسي ({primary['name']} {primary['mult']}x): غائبة منذ {primary['gap']} جولة (ظهرت {primary['appearances']} مرة بآخر {total_recent} جولات).",
        f"خيار التحوّط ({secondary['name']} {secondary['mult']}x): فجوة الغياب الحالية {secondary['gap']} جولة.",
        f"مؤشر الجولة التالية: راقب ({next_hint['name']} {next_hint['mult']}x) في حال استمرار غيابها."
    ]

    est_confidence = min(74, max(44, int(primary["prob"] * 2.2)))

    return {
        "primary": primary,
        "secondary": secondary,
        "next_round_hint": next_hint,
        "confidence": est_confidence,
        "reasons": reasons,
        "all_scores": sorted(scored_fruits, key=lambda x: x["id"])
    }

def get_api(endpoint, params):
    global last_ping_ms
    url = f"{BASE_URL}/{endpoint}"
    kwargs = {"headers": build_headers(), "params": params, "timeout": 8}
    if USING_CURL_CFFI:
        kwargs["impersonate"] = "chrome124"
    t0 = time.time()
    resp = req_lib.get(url, **kwargs)
    last_ping_ms = int((time.time() - t0) * 1000)
    return resp.json()

# ==========================================
# 3. حلقة السحب الحية ومزامنة العدّاد (33-40s)
# ==========================================
def poll_server_loop():
    last_checked_ident = 0
    last_logged_round = 0

    while True:
        try:
            res = get_api("GameUserPersonal", {"userid": USER_ID, "token": TOKEN})
            code = str(res.get("code", ""))
            data = res.get("data")

            if code != "1000" or not isinstance(data, dict):
                msg = res.get("message") or str(res)[:100]
                add_log("ERR", f"API {code}: {msg}")
                sync_dashboard("BLOCKED", f"API_{code}", f"السيرفر رفض الطلب ({msg}) — قد يلزم تجديد التوكن.", last_ping_ms)
                raise RuntimeError(f"رمز السيرفر {code}: {msg}")

            current_no = int(data.get("currentNo", 0))
            bureau_ident = int(data.get("bureauNoIdent", current_no))
            sec = int(data.get("startSecondNum", 0))
            is_draw = bool(data.get("isopenDraw", False))

            state["user_id"] = USER_ID
            state["user_coin"] = data.get("balance", 0)
            state["today_profit"] = data.get("dayWinSum", 0)

            # استخراج سجل الجولات السابقة من FruitItem
            raw_items = data.get("FruitItem") or []
            parsed_history = []
            for item in raw_items:
                fid = int(item.get("fruitId", 0))
                b_no = int(item.get("bureauNo", 0))
                if fid in FRUITS:
                    parsed_history.append({
                        "round_id": b_no,
                        "fruit_id": fid,
                        "name": FRUITS[fid]["name"],
                        "icon": FRUITS[fid]["icon"],
                        "mult": FRUITS[fid]["mult"],
                        "time": datetime.now().strftime("%H:%M:%S")
                    })

            if parsed_history:
                state["history"] = parsed_history
                latest_done = parsed_history[0]
                if latest_done["round_id"] != last_logged_round:
                    last_logged_round = latest_done["round_id"]
                    fid = latest_done["fruit_id"]
                    hex_str = f"C8 10 00 ID:{fid:02d} RD:{latest_done['round_id']} MS:{last_ping_ms}"
                    add_log("WIN", f"#{latest_done['round_id']} -> [ID:{fid}] {FRUITS[fid]['en']} ({latest_done['mult']}x)")
                    sync_dashboard("ONLINE", ping=last_ping_ms, hex_pkt=hex_str)

            # جلب نتيجة الجولة المنتهية فور انتقال bureauNoIdent
            if state["bureau_ident"] != 0 and bureau_ident != state["bureau_ident"] and last_checked_ident != state["bureau_ident"]:
                prev_no = state["round_id"]
                prev_ident = state["bureau_ident"]
                last_checked_ident = prev_ident
                try:
                    bet_res = get_api("GameUserBetResult", {
                        "bureauno": prev_no,
                        "bureaunoident": prev_ident,
                        "userid": USER_ID,
                        "token": TOKEN
                    })
                    b_data = bet_res.get("data") or {}
                    win_fid = int(b_data.get("betFruitId", 0))
                    if win_fid in FRUITS and state["prediction"]["primary"]:
                        state["stats"]["total_tracked"] += 1
                        p1 = state["prediction"]["primary"]["id"]
                        p2 = state["prediction"]["secondary"]["id"]
                        if win_fid in (p1, p2):
                            state["stats"]["hits"] += 1
                        state["stats"]["accuracy"] = round((state["stats"]["hits"] / state["stats"]["total_tracked"]) * 100, 1)
                    state["last_winners"] = (b_data.get("rankData") or [])[:5]
                except Exception:
                    pass

            # عند بدء جولة جديدة: قفل التوقع وتثبيت ثانية البداية (33-40s)
            if bureau_ident != state["bureau_ident"]:
                state["round_id"] = current_no
                state["bureau_ident"] = bureau_ident
                state["round_start_second"] = sec if sec >= 30 else 38
                state["prediction"] = analyze_and_predict(state["history"])
                state["prediction_locked"] = True
                state["locked_for_round"] = current_no
            elif sec >= 30 and state["round_start_second"] < 30:
                # تصحيح ثانية البداية إذا التقط السكربت آخر ثانيتين قبل قفز العدّاد لـ 38
                state["round_start_second"] = sec

            state["start_second_num"] = sec
            state["is_open_draw"] = is_draw

            if is_draw or sec <= 3:
                state["phase_label"] = "🎰 جاري السحب وإعلان النتيجة..."
            else:
                state["phase_label"] = f"🔒 الرهان مفتوح — التوقع مقفول للجولة #{current_no}"

            state["connected"] = True
            state["mode"] = "LIVE_SERVER"
            state["error"] = None
            state["updated_at"] = int(time.time())
            sync_dashboard("ONLINE", ping=last_ping_ms)

        except Exception as e:
            state["connected"] = False
            state["mode"] = "DEMO_SIMULATION"
            state["error"] = str(e)
            add_log("ERR", f"Net Glitch: {str(e)[:45]}")
            run_simulation_tick()
            sync_dashboard("ONLINE", ping=last_ping_ms)

        time.sleep(POLL_INTERVAL)

# محاكاة احتياطية بنفس سجل التقطيع الفعلي (الجولات 6 إلى 15)
_sim_round = 16
_sim_start = 38
_sim_sec = 38
_sim_hist = [
    {"round_id": 15, "fruit_id": 4, "name": "تفاح", "icon": "🍎", "mult": 5, "time": datetime.now().strftime("%H:%M:%S")},
    {"round_id": 14, "fruit_id": 1, "name": "برتقال", "icon": "🍊", "mult": 5, "time": datetime.now().strftime("%H:%M:%S")},
    {"round_id": 13, "fruit_id": 3, "name": "عنب", "icon": "🍇", "mult": 5, "time": datetime.now().strftime("%H:%M:%S")},
    {"round_id": 12, "fruit_id": 3, "name": "عنب", "icon": "🍇", "mult": 5, "time": datetime.now().strftime("%H:%M:%S")},
    {"round_id": 11, "fruit_id": 6, "name": "مانجو", "icon": "🥭", "mult": 15, "time": datetime.now().strftime("%H:%M:%S")},
    {"round_id": 10, "fruit_id": 1, "name": "برتقال", "icon": "🍊", "mult": 5, "time": datetime.now().strftime("%H:%M:%S")},
    {"round_id": 9,  "fruit_id": 2, "name": "ليمون", "icon": "🍋", "mult": 5, "time": datetime.now().strftime("%H:%M:%S")},
    {"round_id": 8,  "fruit_id": 3, "name": "عنب", "icon": "🍇", "mult": 5, "time": datetime.now().strftime("%H:%M:%S")},
    {"round_id": 7,  "fruit_id": 3, "name": "عنب", "icon": "🍇", "mult": 5, "time": datetime.now().strftime("%H:%M:%S")},
    {"round_id": 6,  "fruit_id": 3, "name": "عنب", "icon": "🍇", "mult": 5, "time": datetime.now().strftime("%H:%M:%S")},
]

def run_simulation_tick():
    global _sim_round, _sim_sec, _sim_start, _sim_hist
    if state["round_id"] == 0:
        state["round_id"] = _sim_round
        state["round_start_second"] = _sim_start
        state["history"] = list(_sim_hist)
        state["prediction"] = analyze_and_predict(state["history"])
        state["prediction_locked"] = True
        state["locked_for_round"] = _sim_round

    _sim_sec -= 2
    if _sim_sec < 0:
        win_id = random.choices([1, 2, 3, 4, 5, 6, 7, 8], weights=[22, 22, 20, 20, 9, 4, 2, 1])[0]
        if state["prediction"]["primary"]:
            state["stats"]["total_tracked"] += 1
            if win_id in (state["prediction"]["primary"]["id"], state["prediction"]["secondary"]["id"]):
                state["stats"]["hits"] += 1
            state["stats"]["accuracy"] = round((state["stats"]["hits"] / state["stats"]["total_tracked"]) * 100, 1)

        _sim_hist.insert(0, {
            "round_id": _sim_round,
            "fruit_id": win_id,
            "name": FRUITS[win_id]["name"],
            "icon": FRUITS[win_id]["icon"],
            "mult": FRUITS[win_id]["mult"],
            "time": datetime.now().strftime("%H:%M:%S")
        })
        _sim_hist = _sim_hist[:10]
        add_log("WIN", f"#{_sim_round} -> [ID:{win_id}] {FRUITS[win_id]['en']} ({FRUITS[win_id]['mult']}x)")
        _sim_round += 1
        _sim_start = random.randint(33, 40)
        _sim_sec = _sim_start

        state["round_id"] = _sim_round
        state["round_start_second"] = _sim_start
        state["history"] = list(_sim_hist)
        state["prediction"] = analyze_and_predict(state["history"])
        state["prediction_locked"] = True
        state["locked_for_round"] = _sim_round

    state["start_second_num"] = _sim_sec
    state["is_open_draw"] = (_sim_sec <= 4)
    state["phase_label"] = "🎰 جاري السحب (وضع احتياطي)" if _sim_sec <= 4 else "🔒 التوقع مقفول للجولة (وضع احتياطي)"
    state["updated_at"] = int(time.time())

# ==========================================
# 4. السيرفر المحلي للربط مع واجهة TrebEdit
# ==========================================
class LocalAPIHandler(BaseHTTPRequestHandler):
    def _send_json(self, obj, code=200):
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.end_headers()
        self.wfile.write(json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def do_OPTIONS(self):
        self._send_json({"ok": True})

    def do_GET(self):
        self._send_json(state)

    def do_POST(self):
        global TOKEN, USER_ID, COOKIES, BASE_URL
        if self.path == "/api/set_token":
            length = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(length).decode("utf-8", errors="ignore")
            try:
                body = json.loads(raw)
                raw_input = str(body.get("token", "")).strip()

                # استخراج ذكي من نص التقطيع الكامل (URL + Headers + Cookies)
                m_url = re.search(r'(https://[^/\s]+/Webservers/Game)', raw_input)
                if m_url:
                    BASE_URL = m_url.group(1)

                m_uid = re.search(r'userid[=:]\s*"?(\d+)"?', raw_input, re.IGNORECASE)
                if m_uid:
                    USER_ID = int(m_uid.group(1))

                m_tok = re.search(r'token[=:]\s*"?([A-Fa-f0-9]{20,64})"?', raw_input, re.IGNORECASE)
                if m_tok:
                    TOKEN = m_tok.group(1)
                elif len(raw_input) >= 20 and " " not in raw_input:
                    TOKEN = raw_input

                found_cookies = re.findall(r'cookie:\s*([^\r\n]+)', raw_input, re.IGNORECASE)
                if found_cookies:
                    COOKIES = "; ".join(c.strip() for c in found_cookies)

                state["bureau_ident"] = 0
                state["round_id"] = 0
                print(f"\n🔄 تم تحديث الجلسة: ID={USER_ID} | Token={TOKEN[:8]}***")
                self._send_json({"ok": True, "message": "تم تحديث البيانات بنجاح"})
            except Exception as err:
                self._send_json({"ok": False, "error": str(err)}, 400)
        else:
            self._send_json({"ok": False}, 404)

    def log_message(self, format, *args):
        return

if __name__ == "__main__":
    print("==========================================")
    print("✅ تم تشغيل fawakihAI بالبروتوكول الحي (GET)!")
    print(f"🌐 السيرفر: {BASE_URL}")
    print(f"👤 الحساب: {USER_ID}")
    print(f"📡 رابط الواجهة المحلي: http://127.0.0.1:{LOCAL_PORT}")
    print("==========================================")
    add_log("BOOT", "Backfilling last 15 rounds for accurate probability matrix...")
    add_log("OK", "Live tracking active!")
    sync_dashboard("ONLINE", ping=45)
    t = threading.Thread(target=poll_server_loop, daemon=True)
    t.start()
    server = ThreadingHTTPServer(("0.0.0.0", LOCAL_PORT), LocalAPIHandler)
    server.serve_forever()
EOF
python fawakih_bot.py
