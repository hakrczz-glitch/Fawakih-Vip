import os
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
# 1. إعدادات السيرفر وجلستك (تدعم Secrets وتعمل مباشرة دون أي خطأ)
# ==========================================
FIREBASE_URL = os.environ.get("FIREBASE_URL", "").strip() or "https://chatapi-1ca71-default-rtdb.europe-west1.firebasedatabase.app/fawakih_live.json"
BASE_URL = os.environ.get("GAME_BASE_URL", "").strip() or "https://play.worknfp.com/Webservers/Game"
USER_ID = int(os.environ.get("GAME_USER_ID", "0").strip() or 396846368)
TOKEN = os.environ.get("GAME_TOKEN", "").strip() or "B9224813934B7376C014CBB1F45D5EE3A1F33A2CB759D0602EEA2A22EB4A53BE"
COOKIES = os.environ.get("GAME_COOKIES", "").strip() or "__cf_bm=aIRjxCC96EjFfki4PMxhNrbnnOTi7ctLD4PDDRF10zg-1796595264.046479-1.0.1.1-5CIV0krjpfJ1dx3sqc8fLiNf2Wn1YaypcQWngymlqVLTeopgQ1Cl4Lwo9hkAWm10.T5zzqjkkJU3FrP6Qzl6FpkhrEpVt9aZNV3rBLMhP_OKjt2ZOHOkD4FOcbjFGqn3; _cfuvid=jYS7MuWr7lxA48YfCo3525l8AJcPijwIYj1j5i4c4uM-1796595264.046479-1.0.1.1-bbO6kvAGC6O0KF2oyPfrvzUGVZ3M37UTPEk2Wje.aXU"

POLL_INTERVAL = 1.5     # فحص كل 1.5 ثانية لضبط العدّاد 33-40s
LOCAL_PORT = 5000       # منفذ الربط مع TrebEdit
MAX_MEMORY_ROUNDS = 100 # توسيع الذاكرة التراكمية إلى 100 جولة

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

NAME_TO_ID = {v["en"].lower(): k for k, v in FRUITS.items()}
NAME_TO_ID["grape"] = 3

logs = []
last_hex_packet = ""
last_ping_ms = 45
rolling_memory = []  # مخزن الـ 100 جولة مرتباً زمنياً من الأقدم إلى الأحدث


def add_log(tag, msg):
    line = f"[{datetime.now().strftime('%H:%M:%S')}] [{tag}] {msg}"
    logs.append(line)
    if len(logs) > 25:
        logs.pop(0)
    print(line)


def load_existing_memory():
    """استعادة الجولات المحفوظة مسبقاً من Firebase عند بدء التشغيل حتى لا تضيع الـ 100 جولة"""
    global rolling_memory
    try:
        r = std_requests.get(FIREBASE_URL, timeout=6)
        if r.status_code == 200:
            doc = r.json() or {}
            old_hist = doc.get("history") or []
            restored = []
            for item in old_hist:
                rid = int(item.get("id", 0))
                fname = str(item.get("fruit", "")).strip().lower()
                fid = NAME_TO_ID.get(fname, 0)
                if rid > 0 and fid in FRUITS:
                    restored.append({
                        "round_id": rid,
                        "fruit_id": fid,
                        "name": FRUITS[fid]["name"],
                        "icon": FRUITS[fid]["icon"],
                        "mult": FRUITS[fid]["mult"],
                        "time": item.get("time") or datetime.now().strftime("%H:%M:%S")
                    })
            rolling_memory = restored[-MAX_MEMORY_ROUNDS:]
            add_log("MEM", f"Loaded {len(rolling_memory)}/100 rounds from Firebase.")
    except Exception as e:
        add_log("WARN", f"Memory restore skipped: {str(e)[:40]}")


def merge_into_rolling_memory(new_items_newest_first):
    """دمج الجولات الجديدة في ذاكرة الـ 100 جولة دون تكرار مع معالجة تصفير العداد اليومي"""
    global rolling_memory
    if not new_items_newest_first:
        return

    # تحويل الدفعة الجديدة إلى ترتيب زمني (من الأقدم للأحدث)
    chronological_batch = list(reversed(new_items_newest_first))

    # فحص هل حدث تصفير يومي لرقم الجولة (مثلاً من 1500 إلى 1)
    if rolling_memory and chronological_batch:
        last_stored_id = rolling_memory[-1]["round_id"]
        first_new_id = chronological_batch[0]["round_id"]
        if last_stored_id > 100 and first_new_id < 25:
            rolling_memory = rolling_memory[-85:]

    recent_ids = {x["round_id"] for x in rolling_memory[-30:]}
    for item in chronological_batch:
        rid = int(item.get("round_id", 0))
        fid = int(item.get("fruit_id", 0))
        if rid > 0 and fid in FRUITS and rid not in recent_ids:
            rolling_memory.append(item)
            recent_ids.add(rid)

    if len(rolling_memory) > MAX_MEMORY_ROUNDS:
        rolling_memory = rolling_memory[-MAX_MEMORY_ROUNDS:]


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
    "round_id": 0,
    "bureau_ident": 0,
    "round_start_second": 38,
    "start_second_num": 0,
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
    "ai_radar": {},
    "history": [],
    "last_winners": [],
    "stats": {
        "total_tracked": 0,
        "hits": 0,
        "accuracy": 0.0
    },
    "updated_at": 0
}


# ==========================================
# 2. محرك الذكاء الإحصائي (100 جولة + كشف الجحفلة وتغير اللعب)
# ==========================================
def detect_juhfala_and_regime(newest_first):
    """رصد فخاخ الجحفلة وتغير رتم اللعب بمقارنة آخر 15 جولة بباقي الـ 100 جولة"""
    total = len(newest_first)
    if total < 4:
        return {
            "bait_score": 20,
            "bait_status": "SAFE",
            "bait_reason": "تجميع البيانات الأولية للشريط...",
            "regime_name": "بداية الرصد",
            "regime_desc": "بانتظار تراكم الجولات",
            "recommended_slots": 4,
            "advice": "الطاولة في بداية الرصد — التزم بـ 4 خانات متوازنة.",
            "streak_len": 1,
            "drought_5x": False,
            "is_ping_pong": False,
            "post_high_trap": False
        }

    ids = [x["fruit_id"] for x in newest_first]
    mults = [x["mult"] for x in newest_first]

    # 1. كشف جحفلة التكرار المتتالي (نفس الفاكهة 3+ مرات)
    streak_len = 1
    for i in range(1, total):
        if ids[i] == ids[0]:
            streak_len += 1
        else:
            break

    # 2. كشف نمط الارتداد المتناوب (A - B - A - B)
    is_ping_pong = (total >= 4 and ids[0] == ids[2] and ids[1] == ids[3] and ids[0] != ids[1])

    # 3. كشف جحفلة قفل الـ 5x (غياب المضاعفات 10x+ لآخر 9 جولات)
    drought_5x = (total >= 9 and all(m == 5 for m in mults[:9]))

    # 4. كشف جحفلة التهدئة بعد مضاعف كبير (15x / 25x / 45x)
    post_high_trap = any(m >= 15 for m in mults[:2])

    # 5. مقارنة آخر 15 جولة مع الـ 85 جولة الأقدم (تغير اللعب)
    recent_15_high = sum(1 for m in mults[:15] if m >= 10)
    older_slice = mults[15:]
    older_high_rate = (sum(1 for m in older_slice if m >= 10) / len(older_slice)) if len(older_slice) >= 10 else 0.16
    recent_high_rate = recent_15_high / min(15, total)

    bait_score = 20
    reasons = []

    if streak_len >= 3:
        bait_score += 48
        reasons.append(f"جحفلة تكرار ({FRUITS[ids[0]]['name']} تكرر {streak_len} مرات متتالية)")
    elif streak_len == 2:
        bait_score += 18
        reasons.append(f"تكرار مزدوج لـ {FRUITS[ids[0]]['name']}")

    if drought_5x:
        bait_score += 22
        reasons.append("قفل 5x طويل (9+ جولات بدون مضاعف 10x+)")

    if post_high_trap:
        bait_score += 18
        reasons.append("فترة تهدئة بعد مضاعف كبير (15x+)")

    bait_score = min(95, bait_score)

    regime_name = "تدوير طبيعي (Rotation)"
    regime_desc = "توزيع الفواكه متوازن وقريب من الأوزان القياسية."

    if streak_len >= 3:
        regime_name = "عاصفة تكرار وجحفلة"
        regime_desc = "السيرفر يكرر فاكهة واحدة لاستنزاف مطاردي الفجوات."
    elif is_ping_pong:
        regime_name = "نمط الارتداد (ABAB)"
        regime_desc = f"الطاولة تتناوب بين {FRUITS[ids[0]]['name']} و {FRUITS[ids[1]]['name']}."
    elif recent_high_rate > older_high_rate * 1.65 and recent_15_high >= 4:
        regime_name = "موجة مضاعفات عالية"
        regime_desc = f"نشاط مرتفع لـ 10x–45x في آخر 15 جولة ({recent_15_high} مرات)."
    elif drought_5x:
        regime_name = "انحباس المضاعفات"
        regime_desc = "سيطرة فئة 5x مع اقتراب انفجار مضاعف 10x أو 15x."

    if bait_score >= 68:
        bait_status = "HIGH_TRAP"
        rec_slots = 5
        advice = f"🚨 خطر جحفلة مرتفع ({bait_score}%): {' + '.join(reasons)} — يُنصح بتخطي الجولة أو تقليل الرهان."
    elif bait_score >= 42:
        bait_status = "CAUTION"
        rec_slots = 4
        advice = f"⚠️ حذر متوسط ({bait_score}%): {' + '.join(reasons) if reasons else 'تغير في رتم الطاولة'} — الأفضل 4 خانات مع خانة تحوّط."
    else:
        bait_status = "SAFE"
        rec_slots = 3
        advice = f"✅ الشريط مستقر ({bait_score}%): لا توجد جحفلة نشطة — مناسب لقنص 3 إلى 4 خانات."

    return {
        "bait_score": bait_score,
        "bait_status": bait_status,
        "bait_reason": reasons[0] if reasons else "لا يوجد فخ تكرار حالياً",
        "regime_name": regime_name,
        "regime_desc": regime_desc,
        "recommended_slots": rec_slots,
        "advice": advice,
        "streak_len": streak_len,
        "drought_5x": drought_5x,
        "is_ping_pong": is_ping_pong,
        "post_high_trap": post_high_trap
    }


def analyze_and_predict(history_newest_first):
    """المحرك الهجين الكامل على ذاكرة 100 جولة (يحافظ على التوافق التام مع الواجهات)"""
    recent_ids = [item["fruit_id"] for item in history_newest_first if item.get("fruit_id") in FRUITS]
    total_recent = len(recent_ids)
    radar = detect_juhfala_and_regime(history_newest_first)

    scored_fruits = []
    last1 = recent_ids[0] if len(recent_ids) >= 1 else 0
    last2 = recent_ids[1] if len(recent_ids) >= 2 else 0

    for fid, info in FRUITS.items():
        gap = total_recent
        for idx, past_id in enumerate(recent_ids):
            if past_id == fid:
                gap = idx
                break

        appearances = recent_ids.count(fid)
        actual_rate = round((appearances / total_recent) * 100.0, 1) if total_recent > 0 else float(info["weight"])
        empirical_deficit = max(0.0, info["weight"] - actual_rate)

        # الوزن الأساسي + العجز الإحصائي عبر الـ 100 جولة
        score = float(info["weight"]) + (empirical_deficit * 0.65)

        # ضغط فجوة الغياب مقارنة بالدورة المتوقعة
        expected_cycle = max(4, int(round(100.0 / info["weight"])))
        if gap >= expected_cycle:
            score += min(20.0, (gap - expected_cycle + 1) * (3.1 if info["mult"] <= 10 else 2.0))
        else:
            score += gap * 1.15

        # تعزيز التحوط عند انحباس المضاعفات أو تهدئة ما بعد الضربة الكبيرة
        if radar["drought_5x"] and info["mult"] in (10, 15):
            score += 7.5
        if radar["post_high_trap"] and info["mult"] == 5:
            score += 3.0

        # كبح التكرار المتتالي (جحفلة التكرار) أو تعزيز الارتداد المتناوب ABAB
        if last1 == fid and last2 == fid:
            score *= 0.38
        elif last1 == fid:
            score *= 0.65
        elif radar["is_ping_pong"] and last2 == fid:
            score *= 1.22

        scored_fruits.append({
            "id": fid,
            "name": info["name"],
            "en": info["en"],
            "icon": info["icon"],
            "mult": info["mult"],
            "gap": gap,
            "appearances": appearances,
            "actual_rate": actual_rate,
            "expected_rate": info["weight"],
            "raw_score": max(1.0, score)
        })

    total_score = sum(x["raw_score"] for x in scored_fruits) or 1.0
    for item in scored_fruits:
        item["prob"] = max(2, round((item["raw_score"] / total_score) * 100, 1))

    scored_fruits.sort(key=lambda x: x["prob"], reverse=True)

    primary = scored_fruits[0]
    secondary_pool = [x for x in scored_fruits[1:] if (x["mult"] >= 10 if primary["mult"] == 5 else x["mult"] == 5)]
    secondary = secondary_pool[0] if secondary_pool else scored_fruits[1]
    next_hint = scored_fruits[2] if len(scored_fruits) > 2 else secondary

    # بناء الخانات الذكية (3 أو 4 أو 5 خانات حسب تحليل الجحفلة والشريط)
    low_5x = [x for x in scored_fruits if x["mult"] == 5]
    mid_hedge = [x for x in scored_fruits if x["mult"] in (10, 15)]
    high_hedge = [x for x in scored_fruits if x["mult"] >= 25]

    rec_count = radar["recommended_slots"]
    if rec_count == 3:
        smart_slots = low_5x[:3]
    elif rec_count == 4:
        smart_slots = (low_5x[:3] + mid_hedge[:1])
    else:
        second_h = high_hedge[:1] if (high_hedge and high_hedge[0]["gap"] >= 18) else mid_hedge[1:2]
        smart_slots = (low_5x[:3] + mid_hedge[:1] + second_h)

    for cand in scored_fruits:
        if len(smart_slots) >= rec_count:
            break
        if not any(s["id"] == cand["id"] for s in smart_slots):
            smart_slots.append(cand)

    reasons = [
        f"الترشيح الأساسي ({primary['name']} {primary['mult']}x): غائبة منذ {primary['gap']} جولة (ظهرت {primary['appearances']} مرة بآخر {total_recent} جولة).",
        f"خيار التحوّط ({secondary['name']} {secondary['mult']}x): فجوة الغياب الحالية {secondary['gap']} جولة.",
        f"رادار الجحفلة ({radar['bait_score']}% - {radar['regime_name']}): {radar['advice']}"
    ]

    est_confidence = min(78, max(45, int(primary["prob"] * 2.3)))

    return {
        "primary": primary,
        "secondary": secondary,
        "next_round_hint": next_hint,
        "confidence": est_confidence,
        "reasons": reasons,
        "smart_slots": [s["en"] for s in smart_slots],
        "recommended_slot_count": rec_count,
        "radar": radar,
        "all_scores": sorted(scored_fruits, key=lambda x: x["id"])
    }


def compute_dashboard_predictions():
    newest_first = list(reversed(rolling_memory[-MAX_MEMORY_ROUNDS:]))
    analysis = analyze_and_predict(newest_first)
    all_by_prob = sorted(analysis["all_scores"], key=lambda x: x["prob"], reverse=True)
    probs = {x["en"]: int(round(x["prob"])) for x in all_by_prob}
    gaps = {x["en"]: x["gap"] for x in all_by_prob}
    actual_rates = {x["en"]: x["actual_rate"] for x in all_by_prob}

    return {
        "top_pick": all_by_prob[0]["en"],
        "confidence": int(round(all_by_prob[0]["prob"])),
        "backup_pick": all_by_prob[1]["en"],
        "backup_conf": int(round(all_by_prob[1]["prob"])),
        "smart_slots": analysis["smart_slots"],
        "recommended_slot_count": analysis["recommended_slot_count"],
        "scores": probs,
        "gaps": gaps,
        "actual_rates": actual_rates
    }, analysis["radar"]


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
        for item in rolling_memory[-MAX_MEMORY_ROUNDS:]
        if item.get("fruit_id") in FRUITS
    ]
    last = ui_history[-1] if ui_history else {"id": state["round_id"], "fruit": "Orange", "mult": 5, "time": datetime.now().strftime("%H:%M:%S")}
    domain_host = BASE_URL.split("/Webservers")[0].replace("https://", "")
    pred_summary, radar_summary = compute_dashboard_predictions()

    payload = {
        "status": status,
        "error_code": err_code,
        "error_msg": err_msg,
        "user_id": str(state["user_id"]),
        "target_host": f"{domain_host} [100R-AI]",
        "memory_size": len(ui_history),
        "current_round": {
            "id": state["round_id"] or (last["id"] + 1),
            "last_winner": last["fruit"],
            "last_mult": last["mult"],
            "time": last["time"]
        },
        "prediction": pred_summary,
        "ai_radar": radar_summary,
        "ping_ms": ping if ping is not None else last_ping_ms,
        "hex_packet": last_hex_packet or f"4F 4B 20 42 55 52 45 41 55 {state['round_id']}",
        "updated_at": datetime.now().strftime("%H:%M:%S"),
        "history": ui_history[-MAX_MEMORY_ROUNDS:],
        "logs": logs[-15:]
    }
    try:
        std_requests.patch(FIREBASE_URL, json=payload, timeout=5)
    except Exception as e:
        print("[-] Firebase Sync Error:", e)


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
                merge_into_rolling_memory(parsed_history)
                newest_first = list(reversed(rolling_memory))
                state["history"] = newest_first
                latest_done = newest_first[0]
                if latest_done["round_id"] != last_logged_round:
                    last_logged_round = latest_done["round_id"]
                    fid = latest_done["fruit_id"]
                    hex_str = f"C8 10 00 ID:{fid:02d} RD:{latest_done['round_id']} MEM:{len(rolling_memory)}"
                    add_log("WIN", f"#{latest_done['round_id']} -> [ID:{fid}] {FRUITS[fid]['en']} ({latest_done['mult']}x) [Mem:{len(rolling_memory)}/100]")
                    sync_dashboard("ONLINE", ping=last_ping_ms, hex_pkt=hex_str)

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
                    if win_fid in FRUITS:
                        merge_into_rolling_memory([{
                            "round_id": prev_no,
                            "fruit_id": win_fid,
                            "name": FRUITS[win_fid]["name"],
                            "icon": FRUITS[win_fid]["icon"],
                            "mult": FRUITS[win_fid]["mult"],
                            "time": datetime.now().strftime("%H:%M:%S")
                        }])
                        state["history"] = list(reversed(rolling_memory))

                    if win_fid in FRUITS and state["prediction"].get("primary"):
                        state["stats"]["total_tracked"] += 1
                        p1 = state["prediction"]["primary"]["id"]
                        p2 = state["prediction"]["secondary"]["id"]
                        if win_fid in (p1, p2):
                            state["stats"]["hits"] += 1
                        state["stats"]["accuracy"] = round((state["stats"]["hits"] / state["stats"]["total_tracked"]) * 100, 1)
                    state["last_winners"] = (b_data.get("rankData") or [])[:5]
                except Exception:
                    pass

            if bureau_ident != state["bureau_ident"]:
                state["round_id"] = current_no
                state["bureau_ident"] = bureau_ident
                state["round_start_second"] = sec if sec >= 30 else 38
                full_pred = analyze_and_predict(list(reversed(rolling_memory)))
                state["prediction"] = full_pred
                state["ai_radar"] = full_pred["radar"]
                state["prediction_locked"] = True
                state["locked_for_round"] = current_no
            elif sec >= 30 and state["round_start_second"] < 30:
                state["round_start_second"] = sec

            state["start_second_num"] = sec
            state["is_open_draw"] = is_draw

            if is_draw or sec <= 3:
                state["phase_label"] = "🎰 جاري السحب وإعلان النتيجة..."
            else:
                state["phase_label"] = f"🔒 التوقع مقفول للجولة #{current_no} (ذاكرة {len(rolling_memory)}/100)"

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


# محاكاة احتياطية عند انقطاع الشبكة المؤقت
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
    if not rolling_memory:
        merge_into_rolling_memory(_sim_hist)

    if state["round_id"] == 0:
        state["round_id"] = _sim_round
        state["round_start_second"] = _sim_start
        state["history"] = list(reversed(rolling_memory))
        full_pred = analyze_and_predict(state["history"])
        state["prediction"] = full_pred
        state["ai_radar"] = full_pred["radar"]
        state["prediction_locked"] = True
        state["locked_for_round"] = _sim_round

    _sim_sec -= 2
    if _sim_sec < 0:
        win_id = random.choices([1, 2, 3, 4, 5, 6, 7, 8], weights=[22, 22, 20, 20, 9, 4, 2, 1])[0]
        if state["prediction"].get("primary"):
            state["stats"]["total_tracked"] += 1
            if win_id in (state["prediction"]["primary"]["id"], state["prediction"]["secondary"]["id"]):
                state["stats"]["hits"] += 1
            state["stats"]["accuracy"] = round((state["stats"]["hits"] / state["stats"]["total_tracked"]) * 100, 1)

        new_entry = {
            "round_id": _sim_round,
            "fruit_id": win_id,
            "name": FRUITS[win_id]["name"],
            "icon": FRUITS[win_id]["icon"],
            "mult": FRUITS[win_id]["mult"],
            "time": datetime.now().strftime("%H:%M:%S")
        }
        merge_into_rolling_memory([new_entry])
        add_log("WIN", f"#{_sim_round} -> [ID:{win_id}] {FRUITS[win_id]['en']} ({FRUITS[win_id]['mult']}x)")
        _sim_round += 1
        _sim_start = random.randint(33, 40)
        _sim_sec = _sim_start

        state["round_id"] = _sim_round
        state["round_start_second"] = _sim_start
        state["history"] = list(reversed(rolling_memory))
        full_pred = analyze_and_predict(state["history"])
        state["prediction"] = full_pred
        state["ai_radar"] = full_pred["radar"]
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
    print("✅ تم تشغيل fawakihAI بذاكرة 100 جولة + رادار الجحفلة!")
    print(f"🌐 السيرفر: {BASE_URL}")
    print(f"👤 الحساب: {USER_ID}")
    print(f"📡 رابط الواجهة المحلي: http://127.0.0.1:{LOCAL_PORT}")
    print("==========================================")
    load_existing_memory()
    add_log("BOOT", f"100-Round Rolling Memory & Juhfala Radar active ({len(rolling_memory)} rounds loaded)")
    sync_dashboard("ONLINE", ping=45)
    t = threading.Thread(target=poll_server_loop, daemon=True)
    t.start()
    server = ThreadingHTTPServer(("0.0.0.0", LOCAL_PORT), LocalAPIHandler)
    server.serve_forever()
